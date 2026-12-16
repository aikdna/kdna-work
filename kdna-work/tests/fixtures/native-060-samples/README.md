# Native KDNA 0.6.0 regression assets

These are the Chinese reference assets used by KDNA Work’s offline
Container 0.6.0 activation, projection, and mobile dispatch tests. The original
containers are kept intact so tests exercise real judgment bodies,
catalogs, attachment digests, and rendering limits.

`kdna-whitepaper-2.2.1.zh-CN.kdna` is deduplicated and stored canonically once in
`kdna-work/coworker/data/samples/kdna-whitepaper-2.2.1.zh-CN.kdna` (alongside the English edition).

| Asset | SHA-256 | License | Original release by aikdna |
| --- | --- | --- | --- |
| `kdna-human-writing-system-1.0.1.zh-CN.kdna` | `6ef9948f399bfde2abafc52f2f18321ac6fe54fde0ee3286c70c32cd1e1724d7` | Apache-2.0 | [Writing System 1.0.1](https://github.com/aikdna/kdna-assets/releases/tag/kdna-human-writing-system-1.0.1) |
| `kdna-code-review-system-1.0.2.zh-CN.kdna` | `5e58f86d65b1878d7a8470588f9fab5d3e76422c37f4964a95e23e5d9ea7353c` | Apache-2.0 | [Code Review System 1.0.2](https://github.com/aikdna/kdna-assets/releases/tag/kdna-code-review-system-1.0.2) |
| `kdna-whitepaper-2.2.1.zh-CN.kdna` *(canonical copy in `coworker/data/samples/`)* | `3173893dccceea709fcc646ccdb53431c3d706644056c92a102d2cdbaf7f552a` | CC-BY-4.0 | [KDNA Whitepaper 2.2.1](https://github.com/aikdna/kdna-assets/releases/tag/kdna-whitepaper-2.2.1) |

## Synthetic reading-room fixtures

The browser regression uses the fictional reading room in both versions to verify
that Work can reopen the original and the revision by their exact coordinates.
The JSON drafts accompany the compiled test files.

| Fixture | SHA-256 |
| --- | --- |
| `reading-room.kdna` | `29b4f2799b4da4b20da55426ef21af4205d55a22c791c01cc4ed128ed53c3966` |
| `reading-room-tier1.kdna` | `5ed03c03cb3b80f951e6eda934cd31db661c655729a670e217d958a267df2bba` |
| `reading-room-revision.kdna` | `be2eab4a1ba6da7d236e33bfafce73bf206b0aeb28370bfd1b251a21ae6d20` |

Run each command against an unused output path with the KDNA CLI version pinned
by Work.

```sh
kdna create --draft reading-room.json --output reading-room-check.kdna --allow-create
kdna create --draft reading-room.json --output reading-room-tier1-check.kdna --allow-create --compression rfc0024-tier1
kdna create --draft reading-room-revision.json --output reading-room-revision-check.kdna --allow-create
```
