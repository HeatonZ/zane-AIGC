# Tela render compatibility

## Scope
Preserve the existing prompt flow and add an optional, explicitly bound video storyboard input. Keep the same workflow results across the CLI, the warm renderer and upgrades. No global timeout or deployment setting changes.

## Work and verification
- Keep prompt-only completion receipts recoverable; distinguish changed inputs and uncertain submissions from completed archived media.
- Validate storyboard bounds, expose them through the capability/AI contracts, and align the Tela-specific timeout UI and API.
- Select a compatible renderer before submission, serialize process profile changes, and never repeat a generation after an accepted or ambiguous response.
- Exercise these boundaries with temporary projects and synthetic loopback services; regenerate the public AI contract documents and run the complete project checks. Do not contact real providers.

## Risks and exclusions
The installed renderer's supported routes can differ by version. Unsupported options must not disappear silently, and ambiguous responses must not cause a second generation. No data, credentials, settings, model assets or deployments are part of this change.
