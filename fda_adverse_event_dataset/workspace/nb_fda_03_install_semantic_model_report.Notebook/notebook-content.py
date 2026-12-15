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

# # FDA Drug Adverse Events: Install the Semantic Model and Report
# 
# Installs the **FDA Adverse Events** Direct Lake semantic model and Power BI report into **the workspace this notebook runs in**, on top of the Gold tables built by `nb_fda_02_gold_build`. It runs as the last step of the `pl_fda_one_time_build` pipeline and can also be run on its own.
# 
# | Step | What it does |
# |---|---|
# | 1 | Downloads the semantic model (TMDL) and report (PBIR) files from the [GitHub repository](https://github.com/isinghrana/fabric-samples-healthcare). They use the Fabric Git layout: `FDA Adverse Events.SemanticModel/definition/...` and `FDA Adverse Events.Report/definition/...` |
# | 2 | Points the model's Direct Lake connection at this workspace's lakehouse, then creates the model or updates it if it already exists |
# | 3 | Refreshes the model, which for Direct Lake only reloads table metadata (framing), and waits for the refresh to finish. A failed refresh usually means the Gold tables are missing |
# | 4 | Binds the report to the model and creates the report or updates it if it already exists |
# 
# **Before you run it**
# - The Gold tables must exist. Run `pl_fda_one_time_build`, or `nb_fda_02_gold_build`, first.
# - You need the Contributor role or higher in the workspace.
# 
# **Re-running is safe**: existing items with the same names are updated rather than duplicated, and their IDs stay the same, so links and the Data Agent keep working.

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

# PARAMETERS CELL ********************

p_lakehouse_name = ""                                       # empty = the notebook's default lakehouse (set by nb_fda_install)
p_github_repo = "isinghrana/fabric-samples-healthcare"      # GitHub repository holding the artifacts
p_github_branch = "main"                                    # branch to install from
p_github_folder = "fda_adverse_event_dataset"               # folder holding install-manifest.json and the artifacts
p_refresh = True                                            # refresh (frame) the semantic model after installing it

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Helpers
# 
# - **GitHub** files are read anonymously, because the repository is public. The file list comes from the GitHub tree API, so new report pages or model tables are picked up without changing this notebook.
# - **Fabric REST API** and **Power BI REST API** calls use the token of the user or pipeline owner running the notebook.
# - Long-running operations (HTTP 202) are polled until they finish, and throttled calls (HTTP 429) are retried after the `Retry-After` delay.

# CELL ********************

import base64
import json
import re
import time
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

FABRIC_API = "https://api.fabric.microsoft.com/v1"
POWERBI_API = "https://api.powerbi.com/v1.0/myorg"
FABRIC_PORTAL = "https://app.fabric.microsoft.com"
LRO_TIMEOUT_SECONDS = 900

CONTEXT = notebookutils.runtime.context
WORKSPACE_ID = CONTEXT["currentWorkspaceId"]


def as_bool(value):
    return value if isinstance(value, bool) else str(value).strip().lower() in ("true", "1", "yes")


def param(value, default):
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return default
    return value


LAKEHOUSE_NAME = str(param(p_lakehouse_name, CONTEXT.get("defaultLakehouseName") or "fda_adverse_events_lakehouse")).strip()
GITHUB_REPO = str(param(p_github_repo, "isinghrana/fabric-samples-healthcare")).strip()
GITHUB_BRANCH = str(param(p_github_branch, "main")).strip()
GITHUB_FOLDER = str(param(p_github_folder, "fda_adverse_event_dataset")).strip().strip("/")
REFRESH = as_bool(param(p_refresh, True))

http = requests.Session()
http.mount("https://", HTTPAdapter(max_retries=Retry(
    total=5, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=frozenset(["GET"]), respect_retry_after_header=True)))


def headers():
    return {"Authorization": f"Bearer {notebookutils.credentials.getToken('pbi')}",
            "Content-Type": "application/json"}


def call(method, url, body=None, expected=(200, 201, 202)):
    """Call the Fabric or Power BI REST API, retrying throttled calls."""
    url = url if url.startswith("https://") else f"{FABRIC_API}{url}"
    for _ in range(6):
        response = http.request(method, url, headers=headers(), data=json.dumps(body) if body is not None else None)
        if response.status_code != 429:
            break
        time.sleep(int(response.headers.get("Retry-After", 30)))
    if response.status_code not in expected:
        raise RuntimeError(f"{method} {url} failed: HTTP {response.status_code}\n{response.text[:3000]}")
    return response


def wait_for_operation(response):
    """Poll a Fabric long-running operation (HTTP 202) until it finishes."""
    if response.status_code != 202:
        return
    location = response.headers["Location"]
    deadline = time.time() + LRO_TIMEOUT_SECONDS
    while time.time() < deadline:
        time.sleep(int(response.headers.get("Retry-After", 5)))
        response = call("GET", location, expected=(200, 202))
        state = response.json().get("status") if response.content else None
        if state == "Succeeded":
            return
        if state in ("Failed", "Cancelled"):
            raise RuntimeError(f"Operation {state.lower()}: {response.text[:3000]}")
    raise TimeoutError(f"Operation did not finish within {LRO_TIMEOUT_SECONDS} seconds: {location}")


def list_items(path):
    items, url = [], path
    while url:
        page = call("GET", url).json()
        items.extend(page.get("value", []))
        url = page.get("continuationUri")
    return items


def find_item(item_type, name):
    matches = [i for i in list_items(f"/workspaces/{WORKSPACE_ID}/items?type={item_type}") if i["displayName"] == name]
    if len(matches) > 1:
        raise RuntimeError(f"More than one {item_type} named '{name}' exists; delete the duplicates and rerun.")
    return matches[0] if matches else None


def create_or_update(item_type, name, description, definition):
    """Create the item, or replace the definition of an existing item with the same name."""
    existing = find_item(item_type, name)
    if existing:
        wait_for_operation(call("POST", f"/workspaces/{WORKSPACE_ID}/items/{existing['id']}/updateDefinition",
                                {"definition": definition}))
        return existing["id"], "updated"
    wait_for_operation(call("POST", f"/workspaces/{WORKSPACE_ID}/items",
                            {"displayName": name, "type": item_type, "description": description,
                             "definition": definition}))
    created = find_item(item_type, name)
    if not created:
        raise RuntimeError(f"{item_type} '{name}' was not found after it was created")
    return created["id"], "created"


def part(path, content):
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    return {"path": path, "payload": base64.b64encode(data).decode("ascii"), "payloadType": "InlineBase64"}


lakehouses = [lh for lh in list_items(f"/workspaces/{WORKSPACE_ID}/lakehouses") if lh["displayName"] == LAKEHOUSE_NAME]
if not lakehouses:
    raise RuntimeError(f"Lakehouse '{LAKEHOUSE_NAME}' was not found in this workspace. Run nb_fda_install first.")
LAKEHOUSE_ID = lakehouses[0]["id"]

installed = []   # (type, name, id, action)
print(f"Workspace: {WORKSPACE_ID}")
print(f"Lakehouse: {LAKEHOUSE_NAME} ({LAKEHOUSE_ID})")
print(f"Source:    https://github.com/{GITHUB_REPO}/tree/{GITHUB_BRANCH}/{GITHUB_FOLDER}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 1: Download the model and report files from GitHub
# 
# `install-manifest.json` names the semantic model and report folders. Every file under each folder is downloaded, except the Git-only `.platform` file, and checked **before** anything is created in Fabric.

# CELL ********************

RAW_BASE = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}"


def github_bytes(repo_path):
    url = f"{RAW_BASE}/{quote(repo_path)}"
    response = http.get(url, timeout=60)
    if response.status_code != 200:
        raise RuntimeError(f"Could not download {url}: HTTP {response.status_code}. "
                           "Check p_github_repo, p_github_branch and p_github_folder.")
    return response.content


manifest = json.loads(github_bytes(f"{GITHUB_FOLDER}/install-manifest.json"))
ITEMS_ROOT = f"{GITHUB_FOLDER}/{manifest['itemsFolder']}"

tree = http.get(f"https://api.github.com/repos/{GITHUB_REPO}/git/trees/{quote(GITHUB_BRANCH)}?recursive=1", timeout=60)
if tree.status_code != 200:
    raise RuntimeError(f"Could not list the repository files: HTTP {tree.status_code}\n{tree.text[:500]}")
if tree.json().get("truncated"):
    raise RuntimeError("The GitHub file list was truncated; the repository is too large for the tree API.")
repo_files = [entry["path"] for entry in tree.json()["tree"] if entry["type"] == "blob"]


def download_item(folder):
    """Download every file of an item folder, keyed by its path relative to the folder."""
    prefix = f"{ITEMS_ROOT}/{folder}/"
    paths = [p for p in repo_files if p.startswith(prefix) and not p.endswith("/.platform")]
    if not paths:
        raise RuntimeError(f"No files found under {prefix} on branch {GITHUB_BRANCH}")
    files = {p[len(prefix):]: github_bytes(p) for p in paths}
    print(f"Downloaded {len(files)} files from {prefix}")
    return files


model_entry = manifest["semanticModels"][0]
report_entry = manifest["reports"][0]
model_files = download_item(model_entry["folder"])
report_files = download_item(report_entry["folder"])

for required in ("definition.pbism", "definition/model.tmdl", "definition/expressions.tmdl"):
    if required not in model_files:
        raise RuntimeError(f"The semantic model is missing {required}")
if "definition/report.json" not in report_files:
    raise RuntimeError("The report is missing definition/report.json")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 2: Install the semantic model
# 
# The model's Direct Lake connection (`definition/expressions.tmdl`) contains the OneLake URL of the lakehouse it was built against: `https://onelake.dfs.fabric.microsoft.com/<workspace ID>/<lakehouse ID>`. That URL is replaced with this workspace's ID and lakehouse ID before the model is uploaded.

# CELL ********************

GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
expressions = model_files["definition/expressions.tmdl"].decode("utf-8")
expressions, count = re.subn(rf"onelake\.dfs\.fabric\.microsoft\.com/{GUID}/{GUID}",
                             f"onelake.dfs.fabric.microsoft.com/{WORKSPACE_ID}/{LAKEHOUSE_ID}", expressions)
if count == 0:
    raise RuntimeError("No OneLake connection URL was found in definition/expressions.tmdl")
model_files["definition/expressions.tmdl"] = expressions.encode("utf-8")

MODEL_NAME = model_entry["name"]
model_definition = {"format": "TMDL", "parts": [part(path, data) for path, data in sorted(model_files.items())]}
MODEL_ID, model_action = create_or_update("SemanticModel", MODEL_NAME, model_entry.get("description", ""), model_definition)
installed.append(("Semantic model", MODEL_NAME, MODEL_ID, model_action))
print(f"Semantic model {model_action}: {MODEL_NAME} ({MODEL_ID})")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 3: Refresh the semantic model
# 
# For Direct Lake, a refresh only points the model at the latest version of each Gold Delta table; no data is copied. It runs after every Gold rebuild so reports see the new data. The notebook waits for the refresh and stops with the error details if it fails.

# CELL ********************

refresh_status = "skipped (p_refresh = False)"
if REFRESH:
    refreshes_url = f"{POWERBI_API}/groups/{WORKSPACE_ID}/datasets/{MODEL_ID}/refreshes"
    response = call("POST", refreshes_url, {"type": "full", "notifyOption": "NoNotification"}, expected=(202,))
    refresh_id = response.headers.get("Location", "").rstrip("/").split("/")[-1]
    deadline = time.time() + LRO_TIMEOUT_SECONDS
    status = "Unknown"
    while time.time() < deadline:
        time.sleep(10)
        detail = call("GET", f"{refreshes_url}/{refresh_id}", expected=(200,)).json()
        status = detail.get("status")
        if status in ("Completed", "Failed", "Cancelled", "Disabled"):
            break
    if status != "Completed":
        raise RuntimeError(f"Semantic model refresh ended with status {status}. Check that the Gold tables exist.\n"
                           f"{json.dumps(detail.get('messages') or detail.get('serviceExceptionJson'))[:3000]}")
    refresh_status = "completed"
print(f"Refresh: {refresh_status}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Step 4: Install the report
# 
# In the repository, the report's `definition.pbir` refers to the model by relative path (`../FDA Adverse Events.SemanticModel`), so it opens in Power BI Desktop. The Fabric API needs a reference by model ID instead, so `definition.pbir` is rewritten to point at the model installed in step 2.

# CELL ********************

pbir = json.loads(report_files["definition.pbir"])
pbir["datasetReference"] = {"byConnection": {"connectionString": f"semanticmodelid={MODEL_ID}"}}
report_files["definition.pbir"] = json.dumps(pbir, indent=2).encode("utf-8")

REPORT_NAME = report_entry["name"]
report_definition = {"format": "PBIR", "parts": [part(path, data) for path, data in sorted(report_files.items())]}
REPORT_ID, report_action = create_or_update("Report", REPORT_NAME, report_entry.get("description", ""), report_definition)
installed.append(("Report", REPORT_NAME, REPORT_ID, report_action))
print(f"Report {report_action}: {REPORT_NAME} ({REPORT_ID})")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Summary

# CELL ********************

item_paths = {"Semantic model": "datasets", "Report": "reports"}
rows = "".join(
    f"<tr><td>{item_type}</td><td><a href='{FABRIC_PORTAL}/groups/{WORKSPACE_ID}/{item_paths[item_type]}/{item_id}' "
    f"target='_blank'>{name}</a></td><td>{action}</td><td><code>{item_id}</code></td></tr>"
    for item_type, name, item_id, action in installed)
displayHTML("<h3>FDA adverse events semantic model and report installed</h3>"
            "<table><tr><th>Type</th><th>Name</th><th>Action</th><th>ID</th></tr>" + rows + "</table>"
            f"<p>Semantic model refresh: {refresh_status}.</p>")

for item_type, name, item_id, action in installed:
    print(f"{item_type:<15} {action:<8} {name}  ({item_id})")

notebookutils.notebook.exit(json.dumps({
    "semanticModelId": MODEL_ID, "reportId": REPORT_ID, "refresh": refresh_status,
    "items": [{"type": t, "name": n, "id": i, "action": a} for t, n, i, a in installed]}))

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
