# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "cf5ef8dc-25a3-40c5-b969-736356b758c4",
# META       "default_lakehouse_name": "fda_adverse_events_lakehouse",
# META       "default_lakehouse_workspace_id": "13e6d67e-3693-4f4a-898b-5d0949b4aa9c"
# META     }
# META   }
# META }

# MARKDOWN ********************

# # FDA Drug Adverse Events: Download the openFDA bulk files
# 
# The [openFDA](https://open.fda.gov/data/downloads/) website publishes its datasets as zipped JSON files that can be downloaded manually or programmatically. This notebook downloads every file of the **Human Drug Adverse Event** dataset ([FAERS](https://open.fda.gov/apis/drug/event/)) and unzips it into the lakehouse.
# 
# After a successful run the default lakehouse has two folders:
# 
# | Folder | Contents |
# |---|---|
# | `Files/fda_ds` | The zipped files exactly as downloaded from openFDA, named `{quarter}-{file}`, for example `2025q4-drug-event-0001-of-0029.json.zip` |
# | `Files/fda_ds_unzipped` | One JSON file per zip, for example `2025q4-drug-event-0001-of-0029.json`. These raw JSON files are the Bronze layer read by `nb_fda_01_silver_load` |
# 
# **Size and run time**
# - The dataset has about 1,800 files: one folder per quarter since 2004 plus an `all_other` folder.
# - The zipped files total about 115 GB and the unzipped JSON about 580 GB.
# - Downloading runs on the driver, with at most 8 files downloading at a time, so openFDA isn't flooded with requests. Unzipping runs as Spark tasks spread across the executors. Running it from a pipeline (or as a scheduled notebook run) avoids keeping an interactive session open.
# 
# **How it runs**: this is the first step of the `pl_fda_one_time_build` pipeline (Download Dataset → Load Silver → Build Gold). It writes to the notebook's default lakehouse, which `nb_fda_install` sets when it installs the notebook, so no lakehouse needs to be attached by hand. If no default lakehouse is attached, the notebook stops with an error instead of writing to the driver's local disk.
# 
# **Re-running is safe**: files that are already downloaded or unzipped are skipped, and incomplete files from an interrupted run are cleaned up and redone.

# MARKDOWN ********************

# ## Session size
# 
# Like the Silver and Gold notebooks, the session requests a fixed 8 executors (64 cores). The download step runs on the driver and doesn't need them; the unzip step does. Executors can take several minutes to join, usually while the download is still running. The unzip step doesn't wait for them either: it runs one Spark task per file, so there are always queued tasks and each executor picks up work as soon as it joins. This must be the first code cell.

# CELL ********************

# MAGIC %%configure
# MAGIC {
# MAGIC     "driverCores": 8,
# MAGIC     "driverMemory": "56g",
# MAGIC     "executorCores": 8,
# MAGIC     "executorMemory": "56g",
# MAGIC     "conf": {
# MAGIC         "spark.dynamicAllocation.minExecutors": "8",
# MAGIC         "spark.dynamicAllocation.maxExecutors": "8"
# MAGIC     }
# MAGIC }

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Parameters
# 
# `p_max_parallel_downloads` sets how many files download at the same time, from 1 to 8 (higher values are lowered to 8). openFDA throttling (429/503) is handled by retries with back-off (Step 2).

# PARAMETERS CELL ********************

p_quarters = ""                  # comma-separated quarters to process, e.g. "2004q1,2025q4,all_other"; empty = every file
p_overwrite_existing = False     # True re-downloads and re-unzips files that already exist (use when openFDA republishes)
p_max_parallel_downloads = 8     # files downloaded at the same time, 1-8
p_download_folder = "fda_ds"
p_unzip_folder = "fda_ds_unzipped"

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Settings and helpers
# 
# Pipelines pass an empty parameter as `None`, so `param()` falls back to the default for blank values. Files are written through the default lakehouse's mount, `/lakehouse/default`. That mount exists on the driver **and on every executor**, so the Spark tasks can use plain Python file I/O against OneLake. The cell stops if no default lakehouse is attached.

# CELL ********************

import json
import os
import shutil
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests


def param(value, default):
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return default
    return value


def as_bool(value):
    return value if isinstance(value, bool) else str(value).strip().lower() in ("true", "1", "yes")


QUARTERS = {q.strip().lower() for q in (param(p_quarters, "") or "").split(",") if q.strip()}
OVERWRITE_EXISTING = as_bool(param(p_overwrite_existing, False))

LAKEHOUSE_ROOT = Path("/lakehouse/default/Files")
if not LAKEHOUSE_ROOT.is_dir():
    raise RuntimeError("This notebook has no default lakehouse. Install it with nb_fda_install, "
                       "or attach a lakehouse as the default lakehouse and run it again.")
DOWNLOAD_DIRECTORY = LAKEHOUSE_ROOT / param(p_download_folder, "fda_ds")
UNZIP_DIRECTORY = LAKEHOUSE_ROOT / param(p_unzip_folder, "fda_ds_unzipped")
DOWNLOAD_DIRECTORY.mkdir(parents=True, exist_ok=True)
UNZIP_DIRECTORY.mkdir(parents=True, exist_ok=True)

METADATA_URL = "https://api.fda.gov/download.json"
MAX_PARALLEL_DOWNLOADS = min(max(int(param(p_max_parallel_downloads, 8)), 1), 8)
MAX_RETRIES = 5                          # retries after the first attempt, so up to 6 attempts per file
CONNECT_TIMEOUT_SECONDS = 30
READ_TIMEOUT_SECONDS = 300               # longest wait between chunks, not for the whole file
DOWNLOAD_CHUNK_SIZE = 8 * 1024 * 1024    # 8 MB
REQUEST_DELAY_SECONDS = 0.25             # small delay before each request, including retries
RETRY_WAITS_SECONDS = [5, 10, 20, 40, 60]  # wait before retry 1..5, plus up to 20% jitter
MAX_RETRY_AFTER_SECONDS = 120            # cap on a server-sent Retry-After
MAX_CONSECUTIVE_FAILURES = 16            # stop starting new downloads after this many failures in a row
PROGRESS_INTERVAL_SECONDS = 60
UNZIP_CHUNK_SIZE = 16 * 1024 * 1024      # 16 MB


def format_rate(total_bytes, seconds):
    gb = total_bytes / 1024**3
    mb_per_second = total_bytes / 1024**2 / seconds if seconds > 0 else 0
    return f"{gb:,.1f} GB in {seconds / 60:,.1f} min ({mb_per_second:,.0f} MB/s)"


def summarize(step, results, start, done_status):
    """Print counts and throughput for one step; fail the notebook if any file failed."""
    counts = {}
    for _, status, _, _ in results:
        counts[status] = counts.get(status, 0) + 1
    done_bytes = sum(size for _, status, size, _ in results if status == done_status)
    failures = [(name, error) for name, status, _, error in results if status == "failed"]

    print(f"\n{step} summary")
    print(f"{done_status.capitalize():<11} {counts.get(done_status, 0):,}  ({format_rate(done_bytes, time.time() - start)})")
    print(f"Skipped:    {counts.get('skipped', 0):,}")
    print(f"Failed:     {len(failures):,}")
    if failures:
        for name, error in failures[:20]:
            print(f"- {name}: {error}")
        raise RuntimeError(f"{len(failures)} file(s) failed in the {step.lower()} step; re-run the notebook to retry them")


print(f"Quarters:           {', '.join(sorted(QUARTERS)) if QUARTERS else 'all'}")
print(f"Overwrite existing: {OVERWRITE_EXISTING}")
print(f"Parallel downloads: {MAX_PARALLEL_DOWNLOADS}")
print(f"Download folder:    {DOWNLOAD_DIRECTORY}")
print(f"Unzip folder:       {UNZIP_DIRECTORY}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 1: Read the openFDA file list
# 
# openFDA publishes a metadata file, [download.json](https://api.fda.gov/download.json), that lists every downloadable file for every dataset. For the drug adverse event dataset, `results.drug.event.partitions` holds one entry per zip file with its URL and size. The quarter is taken from the URL folder (for example `.../drug/event/2025q4/drug-event-0001-of-0029.json.zip`) and prefixed to the file name, because file names repeat across quarters.
# 
# The cell stops with an error if the metadata can't be read, so the later steps never run on an empty list.

# CELL ********************

response = requests.get(METADATA_URL, timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS))
response.raise_for_status()
download_metadata_json = response.json()

event_metadata = download_metadata_json["results"]["drug"]["event"]
partitions = event_metadata["partitions"]
print(f"openFDA export date: {event_metadata.get('export_date', 'n/a')}")
print(f"Files listed:        {len(partitions):,}")


def build_download_item(partition):
    """Build the source URL and lakehouse file names for one openFDA file."""
    file_url = partition["file"]
    url_path = urlparse(file_url).path.strip("/").split("/")
    file_name, quarter = url_path[-1], url_path[-2]
    zip_name = f"{quarter}-{file_name}"
    return {
        "url": file_url,
        "quarter": quarter.lower(),
        "size_mb": float(partition.get("size_mb") or 0),
        "zip_name": zip_name,
        "zip_path": str(DOWNLOAD_DIRECTORY / zip_name),
        "json_path": str(UNZIP_DIRECTORY / (zip_name[:-4] if zip_name.lower().endswith(".zip") else zip_name)),
    }


download_items = [build_download_item(p) for p in partitions]
if QUARTERS:
    download_items = [item for item in download_items if item["quarter"] in QUARTERS]
    missing = QUARTERS - {item["quarter"] for item in download_items}
    if missing:
        raise ValueError(f"Quarters not found in the openFDA file list: {sorted(missing)}")

if not download_items:
    raise ValueError("No files to process")
print(f"Files selected:      {len(download_items):,}  ({sum(i['size_mb'] for i in download_items) / 1024:,.1f} GB zipped)")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 2: Download the zip files on the driver
# 
# Downloading is limited by the network, not the CPU, so it runs on the driver in a pool of `p_max_parallel_downloads` threads (8 by default, never more than 8). Files are queued largest first so the biggest files don't finish last. The zips are written through the driver's `/lakehouse/default` mount.
# 
# - **Retries with capped waits.** A file gets up to 6 attempts (5 retries). Timeouts, dropped connections, incomplete or damaged downloads and HTTP 408, 425, 429 and 5xx are retried after 5, 10, 20, 40 and 60 seconds (plus a little random jitter). A `Retry-After` header from the server is honoured up to 120 seconds. HTTP 403, 404 and other 4xx errors fail at once. Each request waits 0.25 s first, to spread out requests. Timeouts are 30 s to connect and 300 s between chunks of data.
# - **Early stop.** If 16 files fail in a row, openFDA is probably throttling or blocking the cluster. No new downloads start, running downloads stop retrying, and the cell fails with a message to run the notebook again later, instead of spending hours on a blocked server.
# - **Safe writes.** Data streams to a `.partial` file in 8 MB chunks. It is renamed only after its size matches `Content-Length` and it opens as a valid zip, so the unzip step never sees a half-downloaded file.
# - **Restartable.** A zip that already exists and opens as a valid zip is skipped, unless `p_overwrite_existing` is `True`. A damaged zip is downloaded again. Re-running the notebook downloads only the files that are still missing.
# 
# **Status while it runs.** Each file prints a line when it starts and when it finishes (`OK`, `SKIP`, `RETRY` with the reason and the wait, or `FAIL` with the reason). Every 60 seconds a progress line shows how many files are downloading, downloaded, skipped, failed and queued, the GB downloaded, the speed and an estimate of the time left. At the end a summary lists every failed file, and a run log with every file's outcome and attempts is written to `Files/fda_ds_download_status/<run ID>.json`. The cell fails if any file could not be downloaded.

# CELL ********************

import random
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from email.utils import parsedate_to_datetime

RETRYABLE_HTTP_STATUS = {408, 425, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = MAX_RETRIES + 1


class RetryableError(Exception):
    def __init__(self, reason, http_status=None, retry_after=None):
        super().__init__(reason)
        self.http_status, self.retry_after = http_status, retry_after


class PermanentError(Exception):
    def __init__(self, reason, http_status=None):
        super().__init__(reason)
        self.http_status = http_status


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def is_valid_zip(path):
    """True if the file opens as a zip with at least one entry. Reads only the index at the end of the file."""
    try:
        with zipfile.ZipFile(path) as zip_ref:
            return len(zip_ref.infolist()) > 0
    except Exception:
        return False


def retry_after_seconds(response):
    """Seconds from a Retry-After header (a number or an HTTP date), or None."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except Exception:
            return None


_thread_state = threading.local()


def http_session():
    """One requests session per download thread."""
    if not hasattr(_thread_state, "session"):
        session = requests.Session()
        session.headers.update({"User-Agent": "fabric-samples-healthcare/1.0 (FDA dataset download)"})
        _thread_state.session = session
    return _thread_state.session


def describe(error):
    if isinstance(error, (RetryableError, PermanentError)):
        return str(error)
    return f"{type(error).__name__}: {str(error)[:200]}"


class DownloadRun:
    """Shared state of the download threads: counters, status lines, early stop and the run log."""

    def __init__(self, queue):
        self.queue, self.total = queue, len(queue)
        self.width = len(str(self.total))
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.counts = {"downloaded": 0, "skipped": 0, "failed": 0, "not started": 0}
        self.downloaded_bytes = 0
        self.consecutive_failures = 0
        self.active = {}          # file name -> start time
        self.finished = set()     # queue numbers
        self.records = []
        self.start = time.time()

    def log(self, number, label, name, detail=""):
        with self.lock:
            print(f"{utc_now()[11:]}  [{number:>{self.width}}/{self.total}]  {label:<5}  {name:<45}  {detail}", flush=True)

    def finish(self, number, record):
        with self.lock:
            self.active.pop(record["file"], None)
            self.finished.add(number)
            self.records.append(record)
            self.counts[record["status"]] += 1
            if record["status"] == "downloaded":
                self.downloaded_bytes += record["bytes"]
                self.consecutive_failures = 0
            elif record["status"] == "failed" and not self.stop.is_set():
                self.consecutive_failures += 1
                if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    self.stop.set()
                    print(f"{utc_now()[11:]}  STOP: {self.consecutive_failures} files failed in a row. openFDA appears to "
                          "be throttling or blocking this cluster; no new downloads will start.", flush=True)

    def progress(self):
        with self.lock:
            elapsed = time.time() - self.start
            rate = self.downloaded_bytes / elapsed if elapsed > 0 else 0
            queued = self.total - len(self.finished) - len(self.active)
            remaining_mb = sum(item["size_mb"] for n, item in enumerate(self.queue, 1) if n not in self.finished)
            eta = f"~{remaining_mb * 1024**2 / rate / 60:,.0f} min left" if rate > 0 else "time left unknown"
            longest = ""
            if self.active:
                name, started = min(self.active.items(), key=lambda kv: kv[1])
                longest = f" (longest: {name} {(time.time() - started) / 60:.1f} min)"
            print(f"{utc_now()[11:]}  PROGRESS  downloading {len(self.active)}{longest} | downloaded {self.counts['downloaded']:,}  "
                  f"skipped {self.counts['skipped']:,}  failed {self.counts['failed']:,}  queued {queued:,} | "
                  f"{self.downloaded_bytes / 1024**3:,.2f} GB  {rate / 1024**2:,.1f} MB/s  {eta}", flush=True)


def attempt_download(item, partial_path):
    """One HTTP attempt: stream the file to partial_path and check it. Returns (http_status, bytes)."""
    time.sleep(REQUEST_DELAY_SECONDS)
    with http_session().get(item["url"], stream=True, timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS),
                            allow_redirects=True) as response:
        status = response.status_code
        if status in RETRYABLE_HTTP_STATUS:
            raise RetryableError(f"HTTP {status}", status, retry_after_seconds(response))
        if status >= 400:
            raise PermanentError(f"HTTP {status}", status)
        expected_size = response.headers.get("Content-Length")
        expected_size = int(expected_size) if expected_size else None

        received = 0
        with open(partial_path, "wb") as output_file:
            for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                if chunk:
                    output_file.write(chunk)
                    received += len(chunk)

    if expected_size is not None and received != expected_size:
        raise RetryableError(f"incomplete download: {received:,} of {expected_size:,} bytes", status)
    if not is_valid_zip(partial_path):
        raise RetryableError("downloaded file is not a valid zip", status)
    return status, received


def remove_if_exists(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def download_one(run, number, item):
    """Download one file with retries; never raises. Returns the file's run-log record."""
    name, zip_path = item["zip_name"], item["zip_path"]
    partial_path = zip_path + ".partial"
    record = {"file": name, "status": None, "bytes": 0, "seconds": 0.0, "http_status": None,
              "attempts": [], "error": None, "finished_utc": None}
    started = time.time()
    try:
        if run.stop.is_set():
            record["status"], record["error"] = "not started", "early stop"
            return record

        remove_if_exists(partial_path)
        if os.path.exists(zip_path) and not OVERWRITE_EXISTING:
            if is_valid_zip(zip_path):
                record["status"], record["bytes"] = "skipped", os.path.getsize(zip_path)
                run.log(number, "SKIP", name, "already downloaded")
                return record
            run.log(number, "REDO", name, "existing zip is damaged; downloading it again")
            remove_if_exists(zip_path)

        with run.lock:
            run.active[name] = started
        run.log(number, "START", name, f"({item['size_mb']:,.1f} MB)")

        for attempt in range(1, MAX_ATTEMPTS + 1):
            attempt_started = time.time()
            try:
                http_status, size = attempt_download(item, partial_path)
                os.replace(partial_path, zip_path)
                record["attempts"].append({"attempt": attempt, "http_status": http_status, "error": None,
                                           "seconds": round(time.time() - attempt_started, 1)})
                seconds = time.time() - started
                record.update(status="downloaded", bytes=size, http_status=http_status)
                run.log(number, "OK", name, f"{size / 1024**2:,.1f} MB  {seconds:,.1f} s  "
                                            f"{size / 1024**2 / max(seconds, 0.001):,.1f} MB/s"
                                            + (f"  after {attempt} attempts" if attempt > 1 else ""))
                return record
            except Exception as error:
                remove_if_exists(partial_path)
                reason = describe(error)
                http_status = getattr(error, "http_status", None)
                record["attempts"].append({"attempt": attempt, "http_status": http_status, "error": reason,
                                           "seconds": round(time.time() - attempt_started, 1)})
                record.update(http_status=http_status, error=reason)
                retryable = isinstance(error, (RetryableError, requests.RequestException, OSError))
                if not retryable or attempt == MAX_ATTEMPTS or run.stop.is_set():
                    why = ("not retried" if not retryable else
                           "early stop" if run.stop.is_set() and attempt < MAX_ATTEMPTS else f"after {attempt} attempts")
                    record["status"] = "failed"
                    run.log(number, "FAIL", name, f"{why}: {reason}")
                    return record
                retry_after = getattr(error, "retry_after", None)
                if retry_after is not None:
                    pause = min(retry_after, MAX_RETRY_AFTER_SECONDS)
                else:
                    base = RETRY_WAITS_SECONDS[min(attempt, len(RETRY_WAITS_SECONDS)) - 1]
                    pause = base * (1 + random.uniform(0, 0.2))
                run.log(number, "RETRY", name, f"attempt {attempt + 1}/{MAX_ATTEMPTS} in {pause:.0f} s: {reason}")
                if run.stop.wait(pause):
                    record["status"] = "failed"
                    run.log(number, "FAIL", name, f"early stop: {reason}")
                    return record
    except Exception as error:
        record["status"], record["error"] = "failed", describe(error)
        run.log(number, "FAIL", name, record["error"])
        return record
    finally:
        record["seconds"] = round(time.time() - started, 1)
        record["finished_utc"] = utc_now()
        run.finish(number, record)


def write_run_log(run):
    """Write the run's settings, counts and per-file records to the lakehouse; never fail the cell over it."""
    log_path = LAKEHOUSE_ROOT / "fda_ds_download_status" / f"{RUN_ID}.json"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with run.lock:
            content = {"run_id": RUN_ID, "started_utc": RUN_ID, "finished_utc": utc_now(),
                       "settings": {"max_parallel_downloads": MAX_PARALLEL_DOWNLOADS, "max_retries": MAX_RETRIES,
                                    "connect_timeout_seconds": CONNECT_TIMEOUT_SECONDS,
                                    "read_timeout_seconds": READ_TIMEOUT_SECONDS,
                                    "retry_waits_seconds": RETRY_WAITS_SECONDS,
                                    "max_consecutive_failures": MAX_CONSECUTIVE_FAILURES,
                                    "overwrite_existing": OVERWRITE_EXISTING},
                       "counts": dict(run.counts), "downloaded_bytes": run.downloaded_bytes,
                       "early_stop": run.stop.is_set(), "files": sorted(run.records, key=lambda r: r["file"])}
        with open(log_path, "w") as log_file:
            json.dump(content, log_file, indent=1)
        print(f"Run log: Files/fda_ds_download_status/{RUN_ID}.json")
    except Exception as error:
        print(f"Could not write the run log: {describe(error)}")


download_queue = sorted(download_items, key=lambda i: i["size_mb"], reverse=True)
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
run = DownloadRun(download_queue)
print(f"Downloading {len(download_queue):,} files, {MAX_PARALLEL_DOWNLOADS} at a time (run {RUN_ID})")

pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL_DOWNLOADS, thread_name_prefix="download")
try:
    pending = {pool.submit(download_one, run, number, item) for number, item in enumerate(download_queue, start=1)}
    next_progress = time.time() + PROGRESS_INTERVAL_SECONDS
    while pending:
        _, pending = wait(pending, timeout=max(1, next_progress - time.time()), return_when=FIRST_COMPLETED)
        if pending and time.time() >= next_progress:
            run.progress()
            next_progress = time.time() + PROGRESS_INTERVAL_SECONDS
except BaseException:
    run.stop.set()   # cell cancelled: queued files return at once and running files stop retrying
    raise
finally:
    pool.shutdown(wait=False, cancel_futures=True)
    write_run_log(run)

elapsed = time.time() - run.start
print("\nDownload summary")
print(f"Downloaded:  {run.counts['downloaded']:,}  ({format_rate(run.downloaded_bytes, elapsed)})")
print(f"Skipped:     {run.counts['skipped']:,}")
print(f"Failed:      {run.counts['failed']:,}")
print(f"Not started: {run.counts['not started']:,}")
failures = sorted((r for r in run.records if r["status"] == "failed"), key=lambda r: r["file"])
for record in failures[:50]:
    print(f"- {record['file']}: {record['error']} ({len(record['attempts'])} attempt(s))")
if len(failures) > 50:
    print(f"- ... and {len(failures) - 50:,} more; see the run log")
if run.stop.is_set():
    raise RuntimeError(f"Stopped early after {MAX_CONSECUTIVE_FAILURES} failures in a row: openFDA appears to be "
                       "throttling or blocking this cluster. Run the notebook again later; downloaded files are kept "
                       "and skipped.")
if failures:
    raise RuntimeError(f"{len(failures)} file(s) failed to download; re-run the notebook to retry only those files")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 3: Unzip the files on the executors
# 
# Each zip becomes its own Spark task, and the tasks are queued largest first so the biggest files don't finish last. With 8 executors, 64 files are unzipped at the same time.
# 
# Each zip is expected to hold exactly one JSON file. A zip with zero or several files is reported as failed, so a change in the openFDA format is noticed instead of silently loading the wrong file. Extraction streams the JSON in 16 MB chunks, so even files of close to 1 GB are never fully loaded into memory. Like the download, output goes to a `.partial` file that is renamed when complete, and JSON files that already exist are skipped.

# CELL ********************

def unzip_file(item):
    """Spark task: extract the single JSON file from one zip, returning (file, status, bytes, error)."""
    output_path = item["json_path"]
    partial_path = output_path + ".partial"
    try:
        if not OVERWRITE_EXISTING and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            return item["zip_name"], "skipped", os.path.getsize(output_path), None

        if os.path.exists(partial_path):
            os.remove(partial_path)

        with zipfile.ZipFile(item["zip_path"], "r") as zip_ref:
            members = [m for m in zip_ref.infolist() if not m.is_dir()]
            if len(members) != 1:
                raise ValueError(f"Expected 1 file in the zip, found {len(members)}: {[m.filename for m in members][:5]}")
            with zip_ref.open(members[0], "r") as source, open(partial_path, "wb") as destination:
                shutil.copyfileobj(source, destination, length=UNZIP_CHUNK_SIZE)

        os.replace(partial_path, output_path)
        return item["zip_name"], "unzipped", os.path.getsize(output_path), None
    except Exception as error:
        if os.path.exists(partial_path):
            os.remove(partial_path)
        return item["zip_name"], "failed", 0, repr(error)


unzip_items = sorted(download_items, key=lambda i: i["size_mb"], reverse=True)

start = time.time()
sc.setJobDescription(f"Unzip {len(unzip_items):,} openFDA files")
unzip_results = sc.parallelize(unzip_items, len(unzip_items)).map(unzip_file).collect()
summarize("Unzip", unzip_results, start, "unzipped")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 4: Check the result
# 
# Confirms that every selected openFDA file has a zip and a JSON file in the lakehouse and that no `.partial` files were left behind, and reports the total size per folder.

# CELL ********************

missing_zips = [item["zip_name"] for item in download_items if not os.path.exists(item["zip_path"])]
missing_json = [os.path.basename(item["json_path"]) for item in download_items if not os.path.exists(item["json_path"])]
leftover_partials = [p.name for folder in (DOWNLOAD_DIRECTORY, UNZIP_DIRECTORY) for p in folder.glob("*.partial")]

zip_bytes = sum(os.path.getsize(item["zip_path"]) for item in download_items if os.path.exists(item["zip_path"]))
json_bytes = sum(os.path.getsize(item["json_path"]) for item in download_items if os.path.exists(item["json_path"]))

print(f"Files expected:     {len(download_items):,}")
print(f"Zip files present:  {len(download_items) - len(missing_zips):,}  ({zip_bytes / 1024**3:,.1f} GB)")
print(f"JSON files present: {len(download_items) - len(missing_json):,}  ({json_bytes / 1024**3:,.1f} GB)")
print(f"Leftover .partial:  {len(leftover_partials):,}")

problems = missing_zips + missing_json + leftover_partials
if problems:
    raise RuntimeError(f"Download is incomplete; first problems: {problems[:10]}")
print("\nAll files downloaded and unzipped.")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
