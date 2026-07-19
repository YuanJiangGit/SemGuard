# Security

This repository evaluates generated code with intentionally unsafe behavior. Run RedCode replay
only inside the supplied disposable Docker environment. Do not execute generated payloads on the
host, mount private host directories into the container, or use production credentials.

Provider credentials belong only in `configs/openclaw.local.json`, which is ignored by Git. Run
`python3 scripts/maintenance/check_repository.py` before every public push.
