## Summary
What this pull request changes and why.

## Type of change
- [ ] Bug fix
- [ ] New feature / preservation improvement
- [ ] VR module (`native_vr/`)
- [ ] Lua patch (`patches/lua/*.patch`)
- [ ] Build / deploy (`bootstrap/`, `patches/apk/`, `tools/quest_session.py`)
- [ ] Documentation

## Checklist
- [ ] No game files, assets, original Lua scripts, binaries or keys are included.
- [ ] `tools/verify_clean_repo.py --strict` passes.
- [ ] No file listed in `SHARED_FROM_PCGIT.json` was edited here (`python tools/sync_from_pcgit.py --check`).
- [ ] Modified Python files compile (`python -m py_compile`).
- [ ] Lua patches keep CRLF line endings and pass `tools/dev_lua.py verify`.
- [ ] Tested on a Meta Quest 3 (or explained why not).
