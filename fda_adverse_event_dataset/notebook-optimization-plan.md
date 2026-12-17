# Pipeline Notebooks: Optimization Plan

> **Scope:** the download notebook (`nb_fda_00_download_dataset`), which is most of this plan (§1–§5), and the session settings of the download, Silver and Gold notebooks (§6).
>
> **Status:** Proposed, not yet implemented. Based on the run in workspace `hlsfdaadverseeventsdemowus002` (pipeline run `65d39dd2-0000-4da5-b938-5e50c92de690`, Spark application `application_1797298397246_0001`), analysed at 03:25 UTC on 2026-12-15.
>
> **Update:** the download step has been reworked; see [download-notebook-plan.md](download-notebook-plan.md). It now follows the original sample notebook: one plain request per file, one at a time, skipping files already downloaded, with unzipping on driver threads. That replaces P0-1, P0-3, P1-3 and the download notebook's session settings in §6.

---

## 1. Summary

The download isn't slow because of Spark. It is slow because, after a fast first half hour, **openFDA's download server stopped serving the cluster**, and the notebook spends up to 50 minutes on each file before it gives up.

- In the first 30 minutes the notebook downloaded **about 110 GB at about 110 MB/s**, nearly the whole dataset.
- No file has downloaded successfully since **02:20**. The remaining small files (about 7 MB each) now take **exactly 50.0 minutes per task** and then fail.
- **145 files have already failed** without anyone seeing it: a task records a failure and moves on, and the list of failures is printed only when the whole step ends.
- The same files download normally from another network (a 6 MB file in 1.4 s). So the server is healthy, and the block is specific to the Fabric cluster's outgoing IP addresses.

**What this means for the current run:** 414 files are left (64 running and 350 queued). If the block continues, they will fail in waves of 64 at 50 minutes each, about **5.5 more hours**. The step then fails, and the pipeline retries it once. **The run was cancelled at 03:34:58 UTC (option A in §7).** The 1,240 zips already downloaded stay in the lakehouse, and a rerun skips them.

The plan below makes the notebook detect throttling in minutes instead of hours, back off and resume on its own, show progress while it runs, and stop doing work that the rest of the pipeline doesn't need.

---

## 2. Evidence

### 2.1 Throughput over time (download job, by task completion time)

| Window (UTC) | Files finished | GB | Aggregate MB/s |
|---|---|---|---|
| 01:37–01:52 | 855 | 96.3 | 109.6 |
| 01:52–02:22 | 466 | 13.0 | 14.8 |
| 02:22–02:52 | 40 | 2.4 | 2.7 |
| 02:52–03:07 | 16 | 0.2 | 0.2 |
| 03:07–03:22 | 8 | 0.1 | 0.1 |

The files are queued largest first, so 1.8 GB of the 113.7 GB is all that's left. The slowdown isn't caused by small files; small files should be the fastest.

### 2.2 Outcomes of finished tasks (checked against the zips in `Files/fda_ds`)

| Outcome | Tasks | Duration pattern |
|---|---|---|
| Zip present (downloaded or skipped) | 1,240 | 1,171 under 5 min; 45 at 10–15 min; 24 at 30–35 min |
| **Zip missing (failed)** | **145** | **78 instant (under 3 s); 64 at exactly 50.0 min; 3 at 10.1 min** |

- **Instant failures** mean an HTTP error status that isn't on the retry list (`status_forcelist` is 408, 425, 429 and 5xx), such as 403 Forbidden. CloudFront returns 403 when a rate-based rule blocks a client.
- **50.0-minute failures** mean the retry policy ran out. Per file, the code allows up to 5 retries, a 300-second read timeout per attempt, and it obeys the server's `Retry-After` header with no upper limit. A long `Retry-After` or repeated read timeouts add up to 50 minutes.
- **10-, 30- and 50-minute successes and failures** are all multiples of the 300-second read timeout. The server accepted the connections and then sent no data.
- Failures are spread across all 9 executors, so it isn't one bad node.

### 2.3 Server check

`download.open.fda.gov` is **Amazon S3 behind CloudFront**. It supports byte ranges (`Accept-Ranges: bytes`), so a partly downloaded file can be resumed. From a non-Fabric network, a file that failed in the cluster downloaded in 1.4 s.

The earlier run that was cancelled (16 concurrent downloads, 2 executors) also stalled after about 41 GB. Lowering concurrency alone doesn't avoid the block; the total volume from the Fabric egress IPs seems to trigger it.

### 2.4 What's missing to confirm the cause

The exact HTTP status codes weren't visible in this run. The Python retry warnings don't reach the executor logs, and the per-file errors were collected only when the step finished. Item P0-1 below, now implemented, fixes this for the next run.

---

## 3. Root causes

| # | Cause | Effect |
|---|---|---|
| 1 | **openFDA/CloudFront throttles or blocks the cluster** after a large, fast burst (about 100 GB in 20 minutes from a few egress IPs) | Requests hang or are refused for an hour or more |
| 2 | **Retry policy too patient for a block:** 300 s read timeout, 5 retries, no limit on `Retry-After`, no time limit per file | Each blocked file holds a task slot for up to 50 minutes |
| 3 | **No circuit breaker:** every task keeps trying its own files on its own, with nothing shared between tasks | Hundreds of files are tried against a server that is refusing all of them |
| 4 | **No visibility while it runs:** results are returned only when the whole download step ends | Failures and stalls are invisible for hours, and the run looks merely "slow" |
| 5 | **Redundant I/O:** zips are written to OneLake, then read back from OneLake to unzip, and kept (about 115 GB) though Silver reads only the JSON | More writes, reads and storage than the pipeline needs |
| 6 | **No resume inside a file:** a dropped connection restarts the file from byte 0 | Wasted transfer on large files (up to 208 MB) |

---

## 4. Recommendations

### P0: Fail fast, back off, and show progress

| # | Change | Details | Expected effect |
|---|---|---|---|
| P0-1 | **Record per-file status and HTTP code as the run goes** (**done**) | Each task writes one JSON record per file (status, MB, seconds, final HTTP status, retry status codes, error, host, time) to `Files/fda_ds_download_status/<run ID>/<file>.json`. The driver runs the download job in a background thread and prints each record as it arrives (every 20 s), plus a line when no file has finished for 5 minutes. Tested on `2004q1` in the dev workspace (downloaded and skipped paths) | Throttling (403/429/503) is visible within minutes and can be diagnosed from the lakehouse |
| P0-2 | **Shorter timeouts and a time limit per file** | Connect timeout 10 s, read timeout 60 s. `Retry-After` capped at 120 s. A deadline per file (for example `max(5 min, size_mb × 3 s)`) after which the file is marked `deferred`, not `failed` | A blocked file holds a slot for about 2–5 minutes instead of 50 |
| P0-3 | **Download in waves, run from the driver, with adaptive back-off** | Replace the single Spark job with a loop of jobs, each a wave of about 200 files, still one task per file and largest first. After each wave the driver prints progress and checks the failure rate. If more than 20% of a wave failed or was deferred (a likely block), it pauses (10 → 20 → 40 min, capped) and then continues with the remaining files. It stops with a clear message when the overall time budget (`p_max_download_minutes`, default 240) runs out | The run waits out a block instead of burning hours. Progress shows in the cell output after every wave |
| P0-4 | **Retry 403 as a throttling signal, within the per-file deadline** | Add 403 to the statuses that are retried with back-off. CloudFront uses 403 for rate-based blocks. A real 403 still fails once the deadline passes | Instant failures (78 in this run) become recoverable |

### P1: Cut work and the chance of being throttled

| # | Change | Details | Expected effect |
|---|---|---|---|
| P1-1 | **Download and unzip in the same task, on the executor's local disk** | Each task downloads the zip to local disk (`/tmp`), extracts the JSON straight to `Files/fda_ds_unzipped`, then deletes the local zip. Unzipping overlaps with the other downloads instead of waiting for all of them | Removes about 115 GB of OneLake writes and 115 GB of reads, and one full pass |
| P1-2 | **Make keeping the zips optional** (`p_keep_zips`, default `False`) | Silver reads only `Files/fda_ds_unzipped`. Keeping the zips is useful only to re-unzip without downloading again | Saves about 115 GB of OneLake storage per install |
| P1-3 | **Limit concurrent downloads** (`p_max_parallel_downloads`, default 24) | Set the wave size in P0-3 to this value, so at most this many downloads run at once while each task is still one file. Late executors still get work, because each wave is spread across all executors | A gentler burst that is less likely to trigger the block. Tune it from the P0-1 logs |
| P1-4 | **Resume partly downloaded files with HTTP Range** | Keep the local partial file. On retry, send `Range: bytes=<size>-` and append. Check the final size against `Content-Length` | No re-transfer after a dropped connection on large files |
| P1-5 | **Pipeline retry tuned to throttling** | Set the Download Dataset activity to retry 2 with a 15-minute interval instead of retry 1 with 5 minutes. The notebook already skips files that are present | Rides out a block that outlasts the notebook's own time budget |

### P2: Avoid downloading at all where possible

| # | Change | Details | Expected effect |
|---|---|---|---|
| P2-1 | **Optional shortcut to an existing copy** (`p_source_onelake_path`) | For repeated demo installs, the installer creates a OneLake shortcut `Files/fda_ds_unzipped` → an existing lakehouse's `Files/fda_ds_unzipped` (same tenant) and skips the download step. Silver works unchanged | A fresh demo install with no download (zero copy) |
| P2-2 | **Incremental refresh by quarter** | Compare openFDA's `export_date` and per-file sizes with the download log. Download only new or changed quarters (for example, the latest quarter each release) | Later updates download GBs instead of about 115 GB |
| P2-3 | **Report the expected time up front** | Print the expected volume and a time range (for example "about 115 GB; 20–40 min if openFDA doesn't throttle") and a link to the download log | Sets expectations; a long run is no longer a surprise |

---

## 5. Proposed design (P0 and P1 together)

```text
driver: read download.json -> queue (largest first), skip files whose JSON already exists
loop until queue empty or time budget spent:
    wave = next p_max_parallel_downloads files
    results = sc.parallelize(wave, len(wave)).map(fetch_and_extract).collect()   # one task per file
    append results to Files/fda_ds/_download_log/<run_id>/...
    print wave summary (ok / deferred / failed, by HTTP code, MB/s, remaining GB)
    deferred files -> back of the queue
    if (failed + deferred) / len(wave) > 20%: pause with back-off (10, 20, 40 min), then continue
fetch_and_extract(file):   # Spark task on an executor
    download to /tmp with Range resume, 10 s connect / 60 s read timeouts,
    retries on 403/408/425/429/5xx with Retry-After capped at 120 s, per-file deadline
    -> deferred on deadline; then unzip /tmp zip -> Files/fda_ds_unzipped/<name>.json (.partial then rename)
    optionally copy the zip to Files/fda_ds (p_keep_zips); delete /tmp files
end: fail the notebook if any file is still missing; print the per-code summary
```

Parameters after the change:

| Parameter | Default | Purpose |
|---|---|---|
| `p_quarters` | `""` | Unchanged |
| `p_overwrite_existing` | `False` | Unchanged |
| `p_max_parallel_downloads` | `24` | Wave size, so the maximum number of downloads at once |
| `p_keep_zips` | `False` | Also keep the zips in `Files/fda_ds` |
| `p_max_download_minutes` | `240` | Overall time budget, including back-off pauses |

The pipeline passes the new parameters through, with the same defaults. The `%%configure` cell stays at 8 executors.

---

## 6. Session configuration (`%%configure`) in the Silver and Gold notebooks

`nb_fda_00_download_dataset`, `nb_fda_01_silver_load` and `nb_fda_02_gold_build` each start with the same `%%configure` cell: Medium nodes (8 cores, 56 GB) and a fixed 8 executors (`spark.dynamicAllocation.minExecutors` = `maxExecutors` = 8). The installer has its own cell that limits it to 1 executor.

### 6.1 Is it needed?

| Notebook | Keep it? | Evidence |
|---|---|---|
| `nb_fda_01_silver_load` | **Yes** | Measured: with the pool's default dynamic allocation, the full Silver load used only 2–3 executors and took **88 minutes**, because each batch's burst of work was too short to trigger scale-up ([medallion plan §3](./medallion-architecture-plan.md)). With 8 fixed executors the estimate is 25–35 minutes. The batch size (`p_files_per_batch` = 128, about 2 read waves on 64 cores) and the partition count (`2 × defaultParallelism`) are tuned for 64 cores |
| `nb_fda_02_gold_build` | **Yes, for now** | The reason given ("large joins and aggregations don't wait on dynamic allocation") is plausible but **not measured**. A full Gold build took 16 minutes with the fixed setting. Its stages are long, so dynamic allocation might scale up on its own; that needs a measured run before the cell is changed |
| `nb_fda_00_download_dataset` | Optional | With one task per file there is always a backlog of tasks, so dynamic allocation would scale up without the fixed setting. The cell is harmless; keep it identical to Silver and Gold so the sessions can be shared (§6.2) |

What the setting does **not** do: it doesn't make nodes arrive sooner. In the runs analysed here, executors joined 2 to 11 minutes after each session started either way. It reserves the executors once they arrive and keeps them for the whole notebook, including driver-only steps such as Gold's validation and semantic model refresh.

**Conclusion:** keep `%%configure` in Silver and Gold. No change is needed now.

### 6.2 Possible improvements

| # | Change | Details | Expected effect |
|---|---|---|---|
| S-1 | **Measure Gold with dynamic allocation** | Run `nb_fda_02_gold_build` once with `minExecutors` = 1 and `maxExecutors` = 8, and compare the time with the 16-minute baseline. Switch only if it is about as fast | Frees executors during light steps, if dynamic allocation keeps up |
| S-2 | **Share one Spark session across the pipeline** | Fabric's high-concurrency mode for pipelines lets notebook activities with the same session tag run in one session. The three notebooks already have the same node size, executor count and default lakehouse. Check first that `%%configure` is accepted in a shared session; if not, set the same values in a workspace environment or custom pool instead | Saves two session starts and two waits of 2–11 minutes for nodes, about 5–20 minutes per pipeline run |
| S-3 | **Release executors during the Gold refresh wait** | Either the refresh step polls for at most a few minutes (Direct Lake refreshes take seconds), or the refresh moves to a lighter final pipeline step | Avoids holding 72 vCores while the notebook only waits |

---

## 7. Immediate options for the current run

**Decision:** option A. The run was cancelled at 03:34:58 UTC.

| Option | What happens | When to choose it |
|---|---|---|
| **A. Cancel now and rerun the pipeline later (chosen)** | Keeps the 1,240 zips already downloaded. A rerun downloads about 560 files (about 2 GB) and then unzips everything. The block may lift in an hour or two | You want the install finished today without waiting hours on a blocked server |
| B. Let it run | It probably finishes failing in about 5.5 hours. The pipeline retries once after 5 minutes, and that retry downloads only the missing files | You can't monitor it, and an overnight finish is fine |
| C. Cancel, implement P0, rerun | The new code handles any remaining block on its own | You want the fix tested against this real case |

---

## 8. Testing plan

1. **Unit:** run `fetch_and_extract` locally against 2–3 openFDA files. Check the Range resume (stop part-way, then resume) and the `deferred` result (unreachable URL with a short deadline).
2. **Small run in Fabric:** `p_quarters = 2004q1,2025q4`. Check the wave summaries, the download log files, the JSON output, and that no zips are kept by default.
3. **Throttle simulation:** point one wave at an endpoint that returns 403/429 with `Retry-After: 600`. Check that the cap, the per-file deadline, the wave back-off and the time budget all apply.
4. **Full run** in a new workspace. Record the total time, the peak MB/s and any blocks seen in the log, and update the run-time figures in `README.md` and `installation-plan.md`.
5. **Regression:** Silver loads the same row counts as before (`meta.results.total` gates).

---

## 9. Open questions

1. **The exact block mechanism** (rate-based 403, or 429/503 with `Retry-After`) is assumed. P0-1 will confirm it on the next run.
2. **How long a block lasts** is unknown. The back-off schedule in P0-3 and the pipeline retry interval (P1-5) may need tuning.
3. **Whether openFDA publishes download guidance** (for example, a recommended request rate) is worth checking before choosing the default for `p_max_parallel_downloads`.
4. **Whether `%%configure` is accepted in a shared pipeline session** (high-concurrency mode) decides how S-2 is implemented.
