---
name: scilifelab-serve
description: Discover public apps and models hosted by SciLifeLab Serve and look up their metadata, citation and API documentation. Use for service discovery and documented public research endpoints.
---

# SciLifeLab Serve

The platform catalogue and a hosted app's inference API are separate surfaces. Use the platform endpoints for discovery, then the app's own documentation for request parameters and response interpretation.

```bash
curl -fsS --max-time 20 https://serve.scilifelab.se/openapi/v1/are-you-there
curl -fsS --max-time 20 https://serve.scilifelab.se/openapi/v1/public-apps
curl -fsS --max-time 20 https://serve.scilifelab.se/openapi/v1/public-apps/5684
```

The list wraps records in `data`. Inspect the current fields and match the requested app by its name or stable ID. A catalogue listing does not establish that the app itself is responding. If asked to use an app, verify its published input contract and use public or synthetic inputs.

For the public ADMET-AI research demo, the [hosted OpenAPI description](https://admet-ai.serve.scilifelab.se/openapi.json) documents repeated `smiles` query parameters. A small public test is:

```bash
curl -fsSG --max-time 30 --data-urlencode 'smiles=CCO' https://admet-ai.serve.scilifelab.se/predict
```

Check `n_compounds`, `unparsed` and `predictions` together. Label AMES and hERG outputs as model scores and QED as a drug-likeness descriptor. Human drug safety requires clinical evidence. Cite the platform record and the app endpoint used. The numeric API ID is separate from the public record slug. The [ADMET-AI record](https://serve.scilifelab.se/records/xa7v0-fk605/) has the model citation. See the [platform API guide](https://serve.scilifelab.se/docs/api-documentation/).

Smoke prompt: “Find the public ADMET-AI record on SciLifeLab Serve and give me its stable record and application URLs.”
