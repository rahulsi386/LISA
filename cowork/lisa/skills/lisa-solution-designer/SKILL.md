---
name: lisa-solution-designer
description: Create editable business, engineering and sequence diagrams and an offline SVG architecture review from a validated Lisa classification in an attached OneDrive project.
---

# Design the classified solution

Use the attached project's `lisa-config.json`. Do not read requirements, choose a
classification by timestamp, send project content to a renderer, or install software.
Run `python scripts/solution_designer.py --config "<attached-project>/lisa-config.json"`
from this skill. Python and Node.js are required; NetworkX, npm, PowerShell,
native resvg, Playwright and an online editor are not.

The runner verifies the classification manifest and artifacts and renders locally.
Show components and products by name. Do not fetch artwork, look for icons in the
project, or add generic symbols in their place.

Return the saved `preview.html` and editable source paths. The review embeds all
three diagrams and can be opened on its own from OneDrive or downloaded and opened
in a browser. The Open SVG, Mermaid and Draw.io links require the rest of the
output folder. Open the standalone review and inspect all three views. Report issues
separately: the runner's hash-bound static checks are not visual or browser evidence.
PNG, browser automation and visual inspection not performed are **not run**. If the
outputs cannot be reopened from the reattached OneDrive project, report the handoff
blocked; do not substitute a chat-only report or declare the design validated.
