# Fix Hot-Update Contract Validation for Starlette Path Converters Plan

## Root Cause
FastAPI strips Starlette path converters (such as `:path` in `/api/v1/code-packages/{package_id}/admin-ui/{asset_path:path}`) when exporting OpenAPI `paths`, whereas `x-zane-operations` preserves the raw Starlette route string. Because `backend/hotupdate/contracts.py` matched keys by raw string equality, `validate_contracts()` failed with `HOT_UPDATE_CONTRACT_CHANGED: operation metadata missing` on any hot-update once a `:path` route existed.

## Changes
1. **`backend/hotupdate/contracts.py`**:
   - Add `_normalize_openapi_path()` (`{param:converter}` -> `{param}`) and apply it in `_metadata_map()` and `_validate_public_surface()`.
2. **`scripts/test_backend_hotupdate_host.py`**:
   - Add `test_contracts_normalize_starlette_path_converters` covering both `_validate_existing_operations` and `_validate_public_surface`.
3. **`scripts/test_backend_hotupdate_admission.py`**:
   - Update `runtime._workflow` test mock return tuple to `(1, "version-1", {"steps": [{"id": "f"}]})` to match `PackageRuntime._workflow`'s 3-tuple signature introduced in `f7afa9c`.
4. **`package.json`**:
   - Bump version from `0.11.30` to `0.11.31`.

## Verification
- `python -m unittest scripts/test_backend_hotupdate_host.py scripts/test_backend_hotupdate_admission.py -v`
- `bun run ci:local`
