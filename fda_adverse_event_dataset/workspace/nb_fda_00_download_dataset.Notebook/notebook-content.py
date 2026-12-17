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
# - The download follows the original sample notebook (`analytics-bi-largecomplex-jsondataset/01-FDA-Download-DrugEvent-Dataset.ipynb`), which has always run reliably: **one plain HTTP request per file, one file at a time, in the order openFDA lists them**. Unzipping then runs 8 files at a time on the driver.
# 
# **How it runs**: this is the first step of the `pl_fda_one_time_build` pipeline (Download Dataset → Load Silver → Build Gold). It writes to the notebook's default lakehouse, which `nb_fda_install` sets when it installs the notebook, so no lakehouse needs to be attached by hand.
# 
# **Re-running is safe**: zips that are already downloaded and JSON files that are already unzipped are skipped, so a re-run only does the work that is missing.

# MARKDOWN ********************

# ## Session size
# 
# Downloading and unzipping both run on the driver and don't use Spark executors, so the session is kept as small as possible: one executor, the minimum a session can have, with a Medium (8-core, 56 GB) driver. This must be the first code cell.

# CELL ********************

# MAGIC %%configure
# MAGIC {
# MAGIC     "driverCores": 8,
# MAGIC     "driverMemory": "56g",
# MAGIC     "executorCores": 8,
# MAGIC     "executorMemory": "56g",
# MAGIC     "conf": {
# MAGIC         "spark.dynamicAllocation.minExecutors": "1",
# MAGIC         "spark.dynamicAllocation.maxExecutors": "1"
# MAGIC     }
# MAGIC }

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Parameters

# PARAMETERS CELL ********************

p_quarters = ""                  # comma-separated quarters to process, e.g. "2004q1,2025q4,all_other"; empty = every file
p_overwrite_existing = False     # True re-downloads and re-unzips files that already exist (use when openFDA republishes)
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
# Pipelines pass an empty parameter as `None`, so `param()` falls back to the default for blank values. Files are written with plain Python file I/O through the default lakehouse's mount on the driver, `/lakehouse/default`. The cell stops if no default lakehouse is attached.

# CELL ********************

import os
import shutil
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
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
DOWNLOAD_TIMEOUT_SECONDS = (30, 600)     # connect, and longest wait for data; only stops a hung request
MAX_PARALLEL_UNZIPS = 8
UNZIP_CHUNK_SIZE = 16 * 1024 * 1024      # 16 MB


def utc_time():
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def is_valid_zip(path):
    """True if the file opens as a zip with at least one entry. Reads only the index at the end of the file."""
    try:
        with zipfile.ZipFile(path) as zip_ref:
            return len(zip_ref.infolist()) > 0
    except Exception:
        return False


def format_rate(total_bytes, seconds):
    gb = total_bytes / 1024**3
    mb_per_second = total_bytes / 1024**2 / seconds if seconds > 0 else 0
    return f"{gb:,.1f} GB in {seconds / 60:,.1f} min ({mb_per_second:,.0f} MB/s)"


print(f"Quarters:           {', '.join(sorted(QUARTERS)) if QUARTERS else 'all'}")
print(f"Overwrite existing: {OVERWRITE_EXISTING}")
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

response = requests.get(METADATA_URL, timeout=DOWNLOAD_TIMEOUT_SECONDS)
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

# ## Step 2: Download the zip files, one at a time
# 
# Same approach as the original sample notebook: a plain `requests.get` per file, one file at a time, in the order `download.json` lists them, with the whole response read before it is written. Compared with the original:
# - **Clear status for every file**: a line when the download starts, then `OK` with size, time and speed, `SKIP` if it is already downloaded, or `FAILED` with the HTTP status or error.
# - **Already-downloaded files are skipped**: a zip that exists and opens as a valid zip isn't downloaded again (unless `p_overwrite_existing` is `True`); a damaged one is downloaded again.
# - **Errors are caught**: a non-200 response is reported as failed instead of being saved as a zip, and the loop moves on to the next file. Files are written to a `.partial` file and renamed when complete, so a stopped run never leaves a half-written zip.
# 
# There are no retries: failed files are listed at the end, and re-running the notebook downloads only the files that are still missing. The unzip step still runs for every file that was downloaded; the notebook fails at the end (Step 4) if any file is missing.

# CELL ********************

download_counts = {"downloaded": 0, "skipped": 0, "failed": 0}
download_failures = []
downloaded_bytes = 0
total = len(download_items)
width = len(str(total))
download_start = time.time()
print(f"Downloading {total:,} files, one at a time")

for number, item in enumerate(download_items, start=1):
    name, zip_path = item["zip_name"], item["zip_path"]
    partial_path = zip_path + ".partial"
    prefix = f"[{number:>{width}}/{total}]"

    if os.path.exists(zip_path) and not OVERWRITE_EXISTING:
        if is_valid_zip(zip_path):
            download_counts["skipped"] += 1
            print(f"{utc_time()}  {prefix}  SKIP     {name}  (already downloaded)")
            continue
        print(f"{utc_time()}  {prefix}  REDO     {name}  (existing zip is damaged)")

    print(f"{utc_time()}  {prefix}  DOWNLOAD {name}  ({item['size_mb']:,.1f} MB)")
    started = time.time()
    try:
        r = requests.get(item["url"], allow_redirects=True, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} {r.reason}")
        with open(partial_path, "wb") as f:
            f.write(r.content)
        if not is_valid_zip(partial_path):
            raise RuntimeError("downloaded file is not a valid zip")
        os.replace(partial_path, zip_path)

        seconds = time.time() - started
        size = len(r.content)
        downloaded_bytes += size
        download_counts["downloaded"] += 1
        print(f"{utc_time()}  {prefix}  OK       {name}  {size / 1024**2:,.1f} MB in {seconds:,.1f} s "
              f"({size / 1024**2 / max(seconds, 0.001):,.1f} MB/s)")
    except Exception as error:
        if os.path.exists(partial_path):
            os.remove(partial_path)
        reason = str(error)[:300] if isinstance(error, RuntimeError) else f"{type(error).__name__}: {str(error)[:300]}"
        download_counts["failed"] += 1
        download_failures.append((name, reason))
        print(f"{utc_time()}  {prefix}  FAILED   {name}  after {time.time() - started:,.1f} s: {reason}")
    finally:
        r = None   # release the response body before the next file

print("\nDownload summary")
print(f"Downloaded: {download_counts['downloaded']:,}  ({format_rate(downloaded_bytes, time.time() - download_start)})")
print(f"Skipped:    {download_counts['skipped']:,}")
print(f"Failed:     {download_counts['failed']:,}")
for name, reason in download_failures:
    print(f"- {name}: {reason}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 3: Unzip the files, 8 at a time
# 
# Every zip that is present is unzipped by a pool of 8 threads on the driver, largest first so the biggest files don't finish last. Each file prints a line when it is unzipped, skipped (the JSON already exists) or failed.
# 
# Each zip is expected to hold exactly one JSON file. A zip with zero or several files is reported as failed, so a change in the openFDA format is noticed instead of silently loading the wrong file. Extraction streams the JSON in 16 MB chunks, so even files of close to 1 GB are never fully loaded into memory. Output goes to a `.partial` file that is renamed when complete.

# CELL ********************

def unzip_file(item):
    """Extract the single JSON file from one zip, returning (status, bytes, error)."""
    output_path = item["json_path"]
    partial_path = output_path + ".partial"
    try:
        if not OVERWRITE_EXISTING and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            return "skipped", os.path.getsize(output_path), None

        if os.path.exists(partial_path):
            os.remove(partial_path)

        with zipfile.ZipFile(item["zip_path"], "r") as zip_ref:
            members = [m for m in zip_ref.infolist() if not m.is_dir()]
            if len(members) != 1:
                raise ValueError(f"Expected 1 file in the zip, found {len(members)}: {[m.filename for m in members][:5]}")
            with zip_ref.open(members[0], "r") as source, open(partial_path, "wb") as destination:
                shutil.copyfileobj(source, destination, length=UNZIP_CHUNK_SIZE)

        os.replace(partial_path, output_path)
        return "unzipped", os.path.getsize(output_path), None
    except Exception as error:
        if os.path.exists(partial_path):
            os.remove(partial_path)
        return "failed", 0, repr(error)[:300]


unzip_items = sorted((i for i in download_items if os.path.exists(i["zip_path"])), key=lambda i: i["size_mb"], reverse=True)
unzip_width = len(str(len(unzip_items)))
print_lock = threading.Lock()


def unzip_and_report(number, item):
    started = time.time()
    status, size, error = unzip_file(item)
    detail = error if error else f"{size / 1024**2:,.1f} MB in {time.time() - started:,.1f} s"
    with print_lock:
        print(f"{utc_time()}  [{number:>{unzip_width}}/{len(unzip_items)}]  {status.upper():<8} {item['zip_name']}  {detail}",
              flush=True)
    return item["zip_name"], status, size, error


print(f"Unzipping {len(unzip_items):,} files, {MAX_PARALLEL_UNZIPS} at a time")
unzip_start = time.time()
with ThreadPoolExecutor(max_workers=MAX_PARALLEL_UNZIPS, thread_name_prefix="unzip") as pool:
    unzip_results = list(pool.map(lambda pair: unzip_and_report(*pair), enumerate(unzip_items, start=1)))

unzip_failures = [(name, error) for name, status, _, error in unzip_results if status == "failed"]
unzipped_bytes = sum(size for _, status, size, _ in unzip_results if status == "unzipped")
print("\nUnzip summary")
print(f"Unzipped: {sum(1 for r in unzip_results if r[1] == 'unzipped'):,}  ({format_rate(unzipped_bytes, time.time() - unzip_start)})")
print(f"Skipped:  {sum(1 for r in unzip_results if r[1] == 'skipped'):,}")
print(f"Failed:   {len(unzip_failures):,}")
for name, error in unzip_failures:
    print(f"- {name}: {error}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 4: Check the result
# 
# Confirms that every selected openFDA file has a zip and a JSON file in the lakehouse and that no `.partial` files were left behind, and reports the total size per folder. The notebook fails here if a download or unzip failed, so the pipeline stops before the Silver load; re-run it to process only the missing files.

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
    raise RuntimeError(f"{len(missing_zips)} zip(s) and {len(missing_json)} JSON file(s) are missing; re-run the notebook "
                       f"to download and unzip only those. First problems: {problems[:10]}")
print("\nAll files downloaded and unzipped.")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }