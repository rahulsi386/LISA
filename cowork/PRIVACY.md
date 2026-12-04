# Lisa data handling

The Lisa plugin asks Copilot Cowork to process the project you select. The analyzer reads `lisa-config.json` and files under `requirements/`. The classifier reads the validated analysis. The runners write extracted content, review batches, reports, ledgers, caches and manifests under the project's `output/analysis/` and `output/classification/` directories. These files can contain quotations, identifiers and paths from your inputs. Protect the output folder as you would the original requirements.

The package declares one remote connector: the public Microsoft Learn MCP endpoint. It receives public reference URLs and generic documentation queries without connector credentials, not customer documents or identifying information. The agent saves the returned Markdown in the classification run folder. Only the explicit direct-download fallback sends ordinary web requests from the runner to Microsoft Learn. The analyzer is not instructed to follow links in source documents.

The plugin does not provide a separate hosted data store or deletion service. Project files remain subject to your OneDrive sharing, retention and deletion policies. Copilot Cowork, OneDrive, Microsoft Learn and any official vendor documentation sites are separate services; their applicable terms, tenant controls and privacy practices still apply. Use only inputs that you are authorized to process in those services.

## Solution Designer

Solution Designer reads the validated classification and writes its model, diagrams, review and evidence under the selected project's `output/design/`. These outputs can disclose topology and controls; protect them like the classification. The designer makes no network requests for artwork, and does not read or write an icon cache. Components are identified by their classified names. No additional connector, credential, hosted rendering service or customer upload is used. Previously generated reviews and caches are left untouched.
