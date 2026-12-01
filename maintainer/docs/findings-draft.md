# Draft findings for service owners

The 1 December 2026 live check returned STALE for these three service contract findings. Each service already starts with Streamable HTTP. The contract check expects the server to read the transport from the environment, with Streamable HTTP as the default. See [Adding a service](../../README.md#adding-a-service).

## BioImage Model Zoo team

**Read the transport setting in the BioImage Model Zoo server**

Maintainer output for `bioimage-model-zoo`, `contract/__main__ transport` (STALE):

```text
server __main__ misses: MCP_TRANSPORT default 'streamable-http'
```

The README says the entry point should read `MCP_TRANSPORT`, `HOST`, and `PORT`. In [the server entry point](../../MCP/bioimage-model-zoo/server.py), pass `os.getenv("MCP_TRANSPORT", "streamable-http")` as the transport.

## Metabolic Atlas team

**Read the transport setting in the Metabolic Atlas server**

Maintainer output for `metabolic-atlas`, `contract/__main__ transport` (STALE):

```text
server __main__ misses: MCP_TRANSPORT default 'streamable-http'
```

The README says the entry point should read `MCP_TRANSPORT`, `HOST`, and `PORT`. In [the server entry point](../../MCP/metabolic-atlas/server.py), pass `os.getenv("MCP_TRANSPORT", "streamable-http")` as the transport.

## SciLifeLab Serve team

**Read the transport setting in the SciLifeLab Serve server**

Maintainer output for `scilifelab-serve`, `contract/__main__ transport` (STALE):

```text
server __main__ misses: MCP_TRANSPORT default 'streamable-http'
```

The README says the entry point should read `MCP_TRANSPORT`, `HOST`, and `PORT`. In [the server entry point](../../MCP/scilifelab-serve/server.py), pass `os.getenv("MCP_TRANSPORT", "streamable-http")` as the transport.
