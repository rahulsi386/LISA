# Lisa for Copilot Cowork

Version **0.3.4** includes [Solution Designer](lisa/skills/lisa-solution-designer/SKILL.md), Requirement Analyzer and Complexity Classifier. The three skills turn an attached OneDrive project into a validated classification, editable architecture diagrams, and a self-contained HTML review. Diagrams identify products by name and use a local sans-serif font; no icons or fonts are downloaded. Microsoft Learn remains the only connector. The plugin does not deploy solutions or publish to a tenant. See [how Lisa handles project data](PRIVACY.md).

## Upload Lisa to Cowork

1. **[Download lisa.zip](dist/lisa.zip?raw=1)**. Upload it as-is; no local build is required. Do not upload the entire `cowork` folder or an individual `SKILL.md`.
2. In Copilot Cowork, select **+ > Customize > Plugins > Upload plugin** and choose the ZIP.
3. In **Share**, choose **Only you** for a personal test or **Specific users in your organization** for a pilot. Add the pilot users, then select **Apply**.

**Administrator-managed installation:** If self-service upload is unavailable or the plugin needs organizational distribution, give the ZIP to your Microsoft 365 administrator. In the admin center, select **Agents > Tools > Registry > Upload**, choose the package, review its skills and connectors, select **Next**, choose the intended users or groups, then select **Install**.

Microsoft Learn: [Upload your own plugin package](https://learn.microsoft.com/copilot/cowork/cowork-plugins#upload-your-own-plugin-package) · [Upload plugins in the admin center](https://learn.microsoft.com/microsoft-agent-365/admin/manage-plugins-skills-mcp-servers#upload-plugins-or-skills).

All three skill runners need Python and Node.js 20+ (`node` on the execution host's `PATH`). Designer routes connectors with a bundled A* search using only the Python standard library; NetworkX is not required. Ajv is included in the ZIP: schema validation runs locally without npm, a network connection, or Python's `jsonschema` package. If Node is unavailable, the skills stop rather than publishing an unvalidated result.

## Try it with a OneDrive project

1. **Prepare a small test folder in OneDrive.** Create the layout below. Save `{"basePath":"."}` in `lisa-config.json`; the dot means the folder containing that file. In `brief.txt`, write a non-sensitive requirement, for example: “Employees need to ask which expenses are reimbursable and receive an answer that cites the travel policy.” Use the exact lowercase name `requirements`.

   ```text
   LISA-pilot/
     lisa-config.json
     requirements/
       brief.txt
   ```

2. **Start a Cowork task and attach the whole folder.** In the **Cowork** tab, open an existing project or select **+** next to **Projects** to create one. From the project's chat input, select **+ > Attach cloud files and folders** and choose `LISA-pilot` in OneDrive. The Cowork project groups your tasks; the attached OneDrive folder holds the files LISA processes.

3. **Run the analyzer.** Send: *“Use `lisa-requirement-analyzer` with the attached `LISA-pilot` folder and its `lisa-config.json`. Save the validated analysis in that project and show me the output paths.”* Open `LISA-pilot/output/analysis/` in OneDrive. Before continuing, confirm it contains a `requirement-analysis_<timestamp>.md`, its `.json` ledger, and the matching `-manifest.json` with `publication.status` set to `validated`.

4. **Classify the same analysis in a new task.** Attach the same OneDrive project folder and send: *“Use `lisa-complexity-classifier` with this config and the latest validated analysis. Use Microsoft Learn for research and show me the classification report and manifest.”* Check `LISA-pilot/output/classification/` for the timestamped Markdown report, JSON result, and `classification-manifest.json`. Keep the run folders, reports and manifests together; the classifier verifies the handoff, not just the report text.

5. **Generate the architecture review.** Reattach the same project and ask: *“Use `lisa-solution-designer` with this config and the validated classification. Show me the review and the editable diagrams.”* Open the returned `preview.html` from OneDrive, or download just that file and open it in a browser. It contains the business architecture, engineering architecture and sequence diagrams. Download the whole output folder to use the Open SVG, Mermaid and Draw.io links.

If you start a new task, reattach the same OneDrive folder. If Cowork can preview the files but cannot read them from Python or save the outputs back to that folder, the run is incomplete. A report pasted into chat is not a substitute for the saved report and its manifest.

Microsoft Learn: [Use projects in Copilot Cowork](https://learn.microsoft.com/copilot/cowork/cowork-projects) · [Work with files in Cowork](https://learn.microsoft.com/copilot/cowork/use-cowork#work-with-files).

## Edit and rebuild the plugin

| Directory | Purpose |
| --- | --- |
| [`lisa/`](lisa/) | The editable Cowork plugin, laid out exactly as it appears when unzipped. Change the [manifest](lisa/manifest.json), entry points, workflows and companions here. Building the ZIP does not rewrite `lisa/`. |
| [`dist/`](dist/) | The uploadable release ZIP. Its root contains `manifest.json`, not an enclosing `lisa/` directory. |
| [`tools/`](tools/) | Packaging, generated-companion maintenance and tests. Companion regeneration and test fixtures read directly from the canonical [`github-copilot/skills/`](../github-copilot/skills/) directory. Neither the tools nor that upstream tree are packaged. |

Edit a skill under `lisa/skills/lisa-<name>/`. Keep each skill self-contained and keep shared helpers consistent across consumers. Do not put tests, build tools, caches or notes in `lisa/`. Adding a companion requires updating the builder's allowed paths; each skill is limited to 20 companions.

From the **repository root**, install the build/test dependencies (`python -m pip install Pillow jsonschema`) and put Node.js 20+ on `PATH`. Run:

```sh
python -B cowork/tools/build.py
python -B -m unittest discover -s cowork/tools
python -B -m unittest discover -s scripts/cowork -p test_classifier.py
```

The builder validates the [Teams v1.29 manifest](https://developer.microsoft.com/json-schemas/teams/v1.29/MicrosoftTeams.schema.json), entry points and companion limits, then archives only `cowork/lisa/` without changing its bytes. `jsonschema` is a build dependency, not a skill runtime dependency. After porting upstream model, renderer, schema or validator changes, run `python -B cowork/tools/designer_package.py` to refresh Designer's derived companions before rebuilding. The two root PNGs identify the plugin in Cowork; neither is used in diagrams.

When changing the validator or upgrading Ajv, run `npm --prefix scripts/cowork ci` and `npm --prefix scripts/cowork run bundle` to regenerate the analyzer and classifier validators. Then run `python -B cowork/tools/designer_package.py` to refresh Designer's copy. Rebuild and commit `cowork/dist/lisa.zip` with the release changes.

Release freshness means that the committed ZIP and a fresh build contain exactly the same ordered paths and uncompressed bytes as `cowork/lisa/`, with DEFLATE compression. Different compressors can encode those bytes differently. A separate test requires two builds with the same toolchain to produce byte-identical ZIPs.

Before committing a plugin change, run the full **Plugin Checks** job locally. On Windows, use Python 3.13 and Node.js 22 as in CI, with `github-copilot/requirements.txt` and the renderer's locked npm dependencies installed. Run `./scripts/Test-LisaRepository.ps1 -Suite Plugin`, then both `unittest` commands above. The first Cowork suite checks the release and the packaged handoff; the second retains the classifier's connector and design-handoff coverage.

## Pilot release checks

Local package tests do not exercise Cowork, Microsoft Learn or OneDrive. Before sharing this version:

For the runtime check, run `python -B cowork/tools/build.py --dev-runtime-check` and privately upload the temporary ZIP it prints **only in an isolated test environment**. Run `lisa-runtime-check` there to verify runtimes, outbound HTTPS, the connector and file persistence. It uses the same app identity: do not distribute this diagnostic build or upload it over a pilot installation. The probe is absent from the released manifest and `dist/lisa.zip`.

For the Learn check, start with an empty classifier run and a validated sample analysis. Record how Cowork transfers the first fetch response to `save-reference` and the resulting ID, byte count and SHA-256. Then start a fresh task with the release ZIP: it must save all expected pages and reach `prepare` without an operator prompt, guessed tool aliases, or re-fetching the first page. A chat message saying the pages were fetched does not establish that handoff.

1. Install `dist/lisa.zip` privately and verify the name **Lisa**, all three skills, and Microsoft Learn with no sign-in.
2. Repeat the walkthrough with **three authorized real requirement sets** on the pilot web and desktop clients. Start fresh tasks for classification and design. Record the analysis and classification manifests, reopen the saved architecture review, and inspect its three SVGs. Record visual evidence separately from the runner's static checks.
3. In each classification result, verify `ms-learn-mcp` was used and `azure-mcp`, `ms-eng-hub-mcp`, and `ms-icm-mcp` are `unavailable`. An inaccessible project, unavailable required connector or incomplete publication is a blocked run, not a pass.
4. Run the Cowork Plugin Evals kit (`gim-home/cowork-plugin-evals`) on the release ZIP. Record the kit revision, results, and any failures before sharing with pilot users.
