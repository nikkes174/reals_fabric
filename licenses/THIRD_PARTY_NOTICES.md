# Third-party notices

## HyperFrames

The local integration uses HyperFrames CLI and Agent Skills `v0.10.43` from [heygen-com/hyperframes](https://github.com/heygen-com/hyperframes/tree/v0.10.43), licensed under Apache-2.0. The upstream license is preserved in [HyperFrames-LICENSE-0.10.43.txt](HyperFrames-LICENSE-0.10.43.txt). The project-local skill installer records each skill's source, pinned tag, and folder hash in `.agents/.skill-lock.json`.

The official registry components in `examples/hyperframes/catalog-demo/` are tracked separately in that project's `hyperframes.lock.json`. Catalog components and their included sample media may have additional license or usage terms; review the upstream item metadata and replace sample media with properly licensed client assets before production use.

The HyperFrames compositions use the GSAP browser library from its upstream distribution. The HTML files retain their source attribution and pinned URL; offline rendering requires a locally licensed copy, as documented in `docs/hyperframes.md`.
