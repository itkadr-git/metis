## Why

The Images adapter pins its internal Responses host to `gpt-5.5`. Once the upstream catalog withdraws that slug for the available account plans, image generation fails with `no_plan_support_for_model` before any upstream request.

## What Changes

- Select the Images host from current API-enabled subscription models with image input.
- Respect authoritative account coverage and API-key account assignments.
- Keep the public `gpt-image-*` model and existing Images translation unchanged.

## Impact

- `app/modules/proxy/api.py`
- Product-path integration coverage in `tests/integration/test_proxy_images.py`
