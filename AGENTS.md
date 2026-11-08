# Car Jarvis release workflow

- Preserve unrelated work already present in the checkout. Stage only files belonging to the current change; review the staged diff before committing.
- For completed user-facing changes, update CHANGELOG.md and overlay/opt/car-jarvis/VERSION (patch for fixes, minor for features), run relevant checks, and create a scoped local commit. Create the matching vX.Y.Z tag for a release. Do not imply a commit or tag is published unless a push succeeded; push when requested.
- Never commit car-jarvis.conf, credentials, cookies, SD-card images, generated BUILD metadata or private Pi state. Respect .gitignore.
- Deploy through the snapshot/health-check workflow. Keep the Pi's VERSION and BUILD consistent with the application code actually installed, and preserve microphone configuration, volume and runtime databases.
