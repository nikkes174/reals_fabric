# HyperFrames registry showcase

This project installs and references the official registry items `chromatic-radial-split`, `carousel-orbit-1`, and `data-chart` using HyperFrames CLI 0.10.43. Their composition source and sample assets remain in `compositions/` and `assets/`; `hyperframes.lock.json` records hashes.

`fabric.timeline.json` stitches the official compositions on one 30 fps landscape timeline. The carousel item includes registry-provided sample music-cover images. Replace those images with client-approved assets before client work and observe the registry item’s current terms. No output video is claimed until render creates and ffprobe validates `output/final.mp4`.

Render with `python fabric.py render --project examples/hyperframes/catalog-demo`.
