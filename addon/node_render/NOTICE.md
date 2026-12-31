# Notices and attribution

Node Render is distributed under GPL-3.0-or-later. The full license is in `LICENSE`.

The project uses the public Blender Python API, Cycles sample subsets and its native EXR merger, and Flamenco's public job-authoring and management interfaces. Normalized light-pass reconstruction follows the pass/color and zero-color semantics in Blender 4.4.3 Cycles. These upstream projects are maintained by their respective contributors. Blender and Flamenco names identify compatibility; they do not imply endorsement.

No Blender binary, Flamenco binary, official Flamenco Python client bundle, third-party demo scene, user render, user hardware history, or user asset is included in the release. Integration fixtures are generated from Blender primitives by this project's test scripts.

The early project explored Flamenco's community single-image job approach. This release implements sample cooperation and a new companion interface rather than distributing the old spatial compositor script.

Distributed sampling, render-farm scheduling, historical performance estimation and work stealing are established techniques. The contribution here is their implementation, validation and user workflow for this tool.

Primary references:

- [Blender Cycles sampling manual](https://docs.blender.org/manual/en/4.4/render/cycles/render_settings/sampling.html)
- [Blender source, v4.4.3](https://projects.blender.org/blender/blender/src/tag/v4.4.3)
- [Flamenco custom job types](https://flamenco.blender.org/usage/job-types/)
- [Flamenco Worker tags](https://flamenco.blender.org/usage/worker-configuration/tags/)
- [Flamenco source](https://projects.blender.org/studio/flamenco)

OpenEXR and Pillow are optional development-test dependencies referenced by the integration suite. The runtime uses the NumPy already bundled with Blender; independent comparison tests also use NumPy. None of these third-party libraries is bundled in the Node Render ZIP. Their respective licenses apply to their distributions.
