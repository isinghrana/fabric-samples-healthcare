# FDA Human Drug Adverse Events: Medallion Architecture on Microsoft Fabric

This sample builds a medallion lakehouse over the openFDA Drug Adverse Event (FAERS) bulk JSON dataset. The raw, unzipped JSON files are Bronze: you bring them into a lakehouse with a OneLake shortcut or an external data share, so they aren't copied. Silver and Gold are Delta tables. Gold serves a Direct Lake semantic model for Power BI, a Fabric Data Agent, and a Rayfin app.

- **Data dictionary and lineage:** [data-dictionary.html](./data-dictionary.html) lists every Silver and Gold table and column, with its source JSON field or derivation
- **Fabric items**, in the [workspace/](./workspace) folder. It uses the Fabric Git integration layout (one `<name>.<Type>` folder per item, exported with the Fabric CLI):
  - [nb_fda_01_silver_load.Notebook](./workspace/nb_fda_01_silver_load.Notebook): loads the JSON files from the lakehouse Files folder into Silver
  - [nb_fda_02_gold_build.Notebook](./workspace/nb_fda_02_gold_build.Notebook): builds Gold from Silver, then refreshes the semantic model
  - [pl_fda_one_time_build.DataPipeline](./workspace/pl_fda_one_time_build.DataPipeline): runs Load Silver → Build Gold
  - [FDA Adverse Events.SemanticModel](./workspace/FDA%20Adverse%20Events.SemanticModel) (TMDL) and [FDA Adverse Events.Report](./workspace/FDA%20Adverse%20Events.Report) (PBIR): the Direct Lake model and Power BI report. Open [FDA Adverse Events.pbip](./workspace/FDA%20Adverse%20Events.pbip) in Power BI Desktop to edit them
- **Installer**, in the [install/](./install) folder: [nb_fda_install.ipynb](./install/nb_fda_install.ipynb) installs everything in the `workspace/` folder, as listed in [install-manifest.json](./install/install-manifest.json) (see Quick install below)
- **Source data:** [openFDA downloads](https://open.fda.gov/data/downloads/) · [Drug adverse event API](https://open.fda.gov/apis/drug/event/)

## Quick install

**Prerequisites:**
- A Fabric workspace on a capacity (F64 recommended)
- The Contributor role or higher
- The unzipped openFDA drug adverse event JSON files, in a location a OneLake shortcut can point to, or offered to you as an external data share from another Fabric tenant

### 1. Create a lakehouse

In the workspace, select **New item → Lakehouse**, enter a name (for example `fda_adverse_events_lakehouse`), and keep **Lakehouse schemas** selected. The notebooks write to the `silver` and `gold` schemas, so the installer stops if schemas are off. See [Create a lakehouse](https://learn.microsoft.com/fabric/data-engineering/create-lakehouse).

### 2. Add the raw JSON files to the lakehouse Files section

Make the unzipped JSON files appear as a folder under the lakehouse's **Files** section. Use one of these options:

- **OneLake shortcut:** in the lakehouse, select **Files → … → New shortcut**, pick the source (for example another lakehouse in OneLake, Azure Data Lake Storage Gen2, or Amazon S3), and select the folder that holds the files. See [OneLake shortcuts](https://learn.microsoft.com/fabric/onelake/onelake-shortcuts).
- **External data share:** if the files are shared with you from another Fabric tenant, open the share link, select **Accept and select a location**, choose this lakehouse, and pick a folder in its **Files** section. Accepting the share creates a shortcut to the shared data. See [Accept an external data share](https://learn.microsoft.com/fabric/governance/external-data-sharing-accept).

Either way, the data is read in place and not copied into the lakehouse; the lakehouse only stores the Silver and Gold tables. The folder must:
- hold the **unzipped** `.json` files directly, not in subfolders;
- keep the openFDA file names, for example `2025q4-drug-event-0001-of-0029.json` (reports outside the quarterly files start with `all_other`). The quarter in the name is how the Silver notebook finds and loads each quarter.

Note the folder's path, starting with `Files/`, for example `Files/fda_ds_unzipped`.

### 3. Import the installer, set the variables, and run it

1. Download [install/nb_fda_install.ipynb](./install/nb_fda_install.ipynb).
2. In the workspace, select **Import → Notebook → From this computer** and pick the file.
3. Open the notebook. In its **Parameters** cell, replace `<TODO>` in:
   - `p_lakehouse_name`: the lakehouse from step 1, for example `fda_adverse_events_lakehouse`
   - `p_source_folder`: the folder from step 2, for example `Files/fda_ds_unzipped`
4. Select **Run all**. You don't need to attach a lakehouse.

The installer:
- first checks that both parameters are set, that the lakehouse exists with schemas enabled, and that `p_source_folder` holds openFDA JSON files. If a check fails, it stops with an error that says what to fix, before it downloads or creates anything;
- installs the two notebooks and the pipeline from this repository, with the lakehouse as the notebooks' default lakehouse and the pipeline reading `p_source_folder`;
- installs the **FDA Adverse Events** semantic model and report, pointed at the lakehouse. They exist right away, but the report shows data only after the pipeline's Build Gold step, which refreshes the model;
- starts the pipeline (Load Silver → Build Gold), then finishes without waiting for it.

Follow the pipeline in its **Run history** or in the **Monitoring hub**. The full dataset can take an hour or more. For a quick demo, set `p_quarters` in the Parameters cell to a few quarters that are in the folder (for example `2025q1,2025q2`). Use `p_github_branch` to install from another branch. Running the installer again updates the items and does not start a second pipeline run while one is in progress.

## Updating the items in the repository

The `workspace/` folder is exported from the development workspace with the [Fabric CLI](https://aka.ms/fabric-cli), for example `fab export "<workspace>.Workspace/nb_fda_01_silver_load.Notebook" -o workspace --format .py -f`. The pipeline in it still refers to the development workspace's notebook and workspace IDs. Those IDs are recorded in `install/install-manifest.json` (`sourceWorkspaceId`, `sourceItemId`), and the installer swaps them for the IDs of the items it installs.

Known Fabric CLI 1.7.0 issue: `fab export --format .py` fails with `string indices must be integers` for a notebook whose text contains the word "cells". Rephrase that text, or export as `.ipynb`.

> FAERS reports are unvalidated and cannot establish causality or incidence, and drug names are derived by simple demo-level rules. See the full [disclaimer](./data-dictionary.html#disclaimer).
