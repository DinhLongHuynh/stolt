---
name: metabolic-atlas
description: Look up public genome-scale metabolic models, metabolites and reactions in Metabolic Atlas, including Human-GEM. Use when a request needs model metadata or curated model components.
---

# Metabolic Atlas

Use the public v2 JSON API. Start by establishing the organism and exact integrated model. Keep the model name and version attached to any component result.

```bash
curl -fsS --max-time 20 https://metabolicatlas.org/api/v2/repository/integrated_models
curl -fsS --max-time 20 https://metabolicatlas.org/api/v2/repository/integrated_models/Human-GEM
```

Use the [API reference](https://metabolicatlas.org/api/v2/swagger/) for the reaction and identifier routes. For component lookups, use an identifier from the specified model and URL-encode path segments and query parameters. For an external identifier, first resolve the mapping with the identifier route and retain any ambiguity. Keep requests below the documented 10 requests/second limit.

Report the returned component ID, the model and version, and the source URL. Describe links as annotations in a curated model. Handle missing results, HTTP errors and unexpected response shapes distinctly.

Smoke prompt: “What version of Human-GEM is in Metabolic Atlas, and what organism and cell type does it represent? Cite the API source.”
