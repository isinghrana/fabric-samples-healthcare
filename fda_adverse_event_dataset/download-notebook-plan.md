# Download notebook optimization plan

> **Status:** superseded. The download notebook was rewritten to follow the original sample notebook (see "Revision 2" below). The rest of this plan is kept as history.
>
> ## Revision 2 (2026-12-16): back to the original sample's download approach
>
> Every retry in the runs with 8, 4 and 1 parallel downloads was an immediate HTTP 429 from openFDA's download host (S3 behind CloudFront), and no file ever succeeded on a retry. The original sample notebook (`analytics-bi-largecomplex-jsondataset/01-FDA-Download-DrugEvent-Dataset.ipynb`) has always run reliably, so `nb_fda_00_download_dataset` now downloads the same way: a plain `requests.get` per file, one at a time, in `download.json` order, with the default User-Agent, no shared session, no streaming and no retries. It adds:
> - a status line per file (`DOWNLOAD`, `OK`, `SKIP`, `REDO`, `FAILED` with the HTTP status or error) and a summary
> - skipping zips that already exist and open as valid zips
> - a non-200 response reported as failed instead of being saved as a zip, and `.partial` files renamed only when complete
> - unzipping on 8 driver threads, with the session reduced to 1 executor
>
> The run-log JSON, early stop and retry loop described below were removed.
>
> **Earlier status:** implemented and tested in Fabric, then revised (§0).
>
> ## 0. Revision (2026-12-16): sequential download, unzip on driver threads
>
> A full run with 4 parallel downloads still hit openFDA throttling: there were many retries, and it ended in the early stop. The notebook now:
> - downloads **one file at a time** (`MAX_PARALLEL_DOWNLOADS = 1`; the `p_max_parallel_downloads` parameter is removed)
> - retries a failed file **4 times, 10 seconds apart**, with no back-off or `Retry-After` handling; the early stop after 16 failures in a row is kept
> - starts the next file **right away** after a successful download (`REQUEST_DELAY_SECONDS` removed); waits happen only before retries
> - **unzips on 8 threads on the driver** (`MAX_PARALLEL_UNZIPS = 8`) instead of Spark tasks, so the session uses **1 executor**
>
> Where the sections below differ from this, this revision wins.
>
> **Scope:** Step 2 (download) of [`nb_fda_00_download_dataset`](workspace/nb_fda_00_download_dataset.Notebook/notebook-content.py) only. Unzip (Step 3), the result check (Step 4), Silver and Gold are unchanged. Background on the earlier throttled runs is in [notebook-optimization-plan.md](notebook-optimization-plan.md).

## 1. Goals

1. **No more than 8 files download at a time.**
2. **Safe to rerun:** files that are already downloaded are skipped.
3. **Sensible retries and waits:** recover from short problems, but give up on a file within minutes rather than hours.
4. **Clear status:** show which files are downloading now, and which succeeded, were skipped, were retried or failed, with the reason.

## 2. What happens today

| Area | Today | Problem |
|---|---|---|
| Concurrency | One Spark task per file, so one download per executor core (64 with 8 executors) | No setting to limit it. A burst of 64 downloads makes throttling more likely |
| Retries | urllib3 `Retry` inside `requests` (5 retries, `backoff_factor=2`, `Retry-After` honoured with no cap) | Retries are hidden, and the waits aren't capped. Files took 50 minutes each before failing |
| Skip check | Zip exists and isn't empty | A damaged zip is skipped and fails later, in the unzip step |
| Status | Each task writes a JSON record per file; the driver checks for new records every 20 s | Nothing shows which files are downloading now, retries show up only when a file finishes, and the status folder gets one file per download |

## 3. Design

### 3.1 Run the downloads on the driver with a pool of 8 threads

- Replace the Spark job (`sc.parallelize(...).mapPartitions(download_partition)`) with `concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PARALLEL_DOWNLOADS)` on the driver.
- Downloading is limited by the network, not the CPU, so the driver handles it easily. The download no longer needs the executors.
- Files are submitted largest first, so the biggest files don't finish last.
- Files are written through the driver's `/lakehouse/default` mount, as they are today.
- Because the threads run in the notebook's own process, they can print status directly. The status polling thread and the per-file status records go away.

### 3.2 Settings

The settings come from an earlier run that worked well. The only change is that up to 8 files download at a time instead of 4.

| Setting | Value | How it's used |
|---|---|---|
| `MAX_PARALLEL_DOWNLOADS` | **8** | Most files downloading at the same time. Set by the parameter `p_max_parallel_downloads` (default `8`); values below 1 are raised to 1 and values above 8 are lowered to 8 |
| `MAX_RETRIES` | 5 | Retries after the first attempt fails, so up to 6 attempts per file |
| `CONNECT_TIMEOUT_SECONDS` | 30 | Time allowed to connect |
| `READ_TIMEOUT_SECONDS` | 300 | Longest wait between chunks of data, not a limit on the whole download |
| `DOWNLOAD_CHUNK_SIZE` | 8 MB | Size of each piece streamed to the `.partial` file |
| `REQUEST_DELAY_SECONDS` | 0.25 | Pause before every request, including retries, to spread out requests |
| `RETRY_WAITS_SECONDS` | 5, 10, 20, 40, 60 | Wait before retries 1–5, plus up to 20% random jitter so threads don't retry together |
| `MAX_RETRY_AFTER_SECONDS` | 120 | Longest wait taken from a `Retry-After` header |
| `MAX_CONSECUTIVE_FAILURES` | 16 | Early stop (§3.4) |

### 3.3 Downloading one file and retrying

The retries are written as an explicit loop instead of urllib3's `Retry`, so each one can be reported. Each download thread has its own `requests.Session`.

```
download(item):
    if zip exists and is a valid zip (and p_overwrite_existing is False): return SKIP
    remove any leftover .partial
    for attempt in 1 .. MAX_RETRIES + 1:
        sleep(REQUEST_DELAY_SECONDS)
        try:
            GET url, stream, timeout=(30, 300)
            if status is not retryable and not 2xx: return FAIL (no retry)
            if status is retryable:                    raise Retryable(status, Retry-After)
            stream to <zip>.partial in 8 MB chunks
            check received bytes == Content-Length       (incomplete -> retryable)
            check the .partial opens as a zip            (damaged -> retryable)
            rename .partial -> zip; return OK
        except Retryable / timeout / connection error:
            remove .partial
            if attempt is the last: return FAIL (last reason)
            wait = min(Retry-After, 120) if given, else RETRY_WAITS_SECONDS[attempt] + jitter
            report RETRY; sleep(wait)
```

| Outcome | Handling |
|---|---|
| Connect or read timeout, connection reset, incomplete or damaged download | Retry |
| HTTP 408, 425, 429, 500, 502, 503, 504 | Retry, honouring `Retry-After` up to 120 s |
| HTTP 403, 404 and other 4xx | Fail at once, no retry |

**Time per file.** The retry waits add up to about 2–3 minutes. With the 300 s read timeout, a file whose data stops arriving partway through can still take up to about 30 minutes over 6 attempts. The early stop (§3.4) makes sure that only happens to the files already running, not to the whole queue.

### 3.4 Early stop when openFDA is blocking the cluster

The earlier runs showed that openFDA can stop serving the Fabric cluster's outgoing IP addresses for hours. Retrying every file in that situation only makes the run longer.

- The driver counts failures in a row across all threads; any successful download resets the count.
- When the count reaches `MAX_CONSECUTIVE_FAILURES` (16), no new downloads start. Downloads already running finish their current attempt but are not retried, the rest of the queue is reported as `not started`, and the cell fails with a message that openFDA appears to be throttling or blocking the cluster and the notebook should be rerun later.
- Files that were skipped don't count toward the limit.

### 3.5 Safe to rerun

- **Skip check:** a zip is skipped if it exists and `zipfile.ZipFile(path)` opens it. Opening reads only the zip's index at the end of the file, so the check is cheap, and a truncated file fails it. A zip that fails the check is deleted and downloaded again, and the reason is reported.
- **Safe writes:** data goes to `<zip>.partial`, which is renamed only after the size and zip checks pass. A `.partial` left over from an interrupted run is deleted before its file is downloaded again.
- **Forced refresh:** `p_overwrite_existing = True` still downloads every file again.
- **Failures:** if any file fails or isn't started, the cell raises an error at the end. A rerun of the notebook, or the pipeline's own retry, downloads only the files that are still missing.

### 3.6 Status reporting

Every line starts with the time in UTC and a `[n/total]` counter. Output is protected by a lock so lines from different threads don't mix.

```
15:40:02  [  12/1812]  START  2025q4-drug-event-0001-of-0029.json.zip  (128.0 MB)
15:40:11  [  12/1812]  OK     2025q4-drug-event-0001-of-0029.json.zip  128.4 MB  9.2 s  14.0 MB/s
15:40:11  [  13/1812]  SKIP   2025q4-drug-event-0002-of-0029.json.zip  already downloaded
15:40:15  [  14/1812]  RETRY  2025q4-drug-event-0003-of-0029.json.zip  attempt 2/6 in 10 s: HTTP 503
15:41:20  [  14/1812]  FAIL   2025q4-drug-event-0003-of-0029.json.zip  after 6 attempts: ReadTimeout (last HTTP 503)
```

- **Progress line every 60 s:** files downloading now, counts of downloaded, skipped, failed and queued files, GB downloaded, average MB/s, and estimated time left.
- **Summary at the end:** counts by outcome, total GB and throughput, and every failed or not-started file with its last error and HTTP status.
- **Run log:** one JSON file, `Files/fda_ds_download_status/<run_id>.json`, written at the end (and also if the cell fails). For each file it holds the outcome, MB, seconds, attempts, the HTTP status or error of each attempt, and the finish time. This replaces today's one-record-per-file status folders.

### 3.7 Code removed or replaced

| Today | After |
|---|---|
| `make_http_session` with urllib3 `Retry` | One shared `requests.Session` and the explicit retry loop (§3.3) |
| `download_partition`, `write_status` | A per-file function run by the thread pool |
| `run_download` thread, `print_new_statuses`, the 20 s polling loop | Status printed directly by the threads, and the 60 s progress line |
| `summarize("Download", ...)` | The download summary (§3.6). `summarize` is still used by the unzip step |

## 4. Docs to update

- The notebook's **Parameters** markdown: remove "There is no download concurrency setting" and describe `p_max_parallel_downloads`.
- The notebook's **Step 2** markdown: driver thread pool, retry and wait policy, early stop, skip check, status output and run log.
- The notebook's intro: downloading runs on the driver and unzipping on the executors.
- [notebook-optimization-plan.md](notebook-optimization-plan.md): note that P0-1 (status records) and P1-3 (limit concurrent downloads) are replaced by this plan.

## 5. Testing

1. **Locally**, with the download functions pointed at a temporary folder:
   - 2–3 small real openFDA files: `OK` on the first run, `SKIP` on the second.
   - A truncated zip in the folder: it is reported, deleted and downloaded again.
   - A URL that returns 404: `FAIL` at once, with no retries.
   - A URL that returns 503 or times out: `RETRY` lines with the expected waits, then `FAIL`.
   - 16 failing URLs in a row: the early stop triggers and the rest of the queue is reported as `not started`.
2. **In Fabric**, with `p_quarters = 2004q1`:
   - Confirm that no more than 8 files download at a time and that the status lines, progress lines, summary and run log are correct.
   - Run it again: every file shows `SKIP`, and the unzip step skips them too.

## 6. Left for later

- **Resuming partly downloaded files with HTTP `Range`:** first check that appending to a file works on the OneLake mount.
- **Session size:** the download no longer needs executors, but the unzip step (Step 3) still runs on them, so the `%%configure` cell stays as it is. Moving unzip to the driver as well would let this notebook use a much smaller session.
