# stolt: SciLifeLab AgentToolKit

AI Agents with open-weight/frontier models are already good at reasoning. What they lack is access to specific, high-quality data and the know-how to use it. Sweden has that data through SciLifeLab. This repo gives the agents a **toolkit** to access these high-quality data.

Each SciLifeLab service gets two pieces:

| Piece          | Folder              | Role                                                                            |
| -------------- | ------------------- | ------------------------------------------------------------------------------- |
| **MCP server** | `MCP/<service>/`    | Lets any agent call the service's API as tools                                  |
| **Skill**      | `skills/<service>/` | When to use the service, how to use it, its pitfalls, and how to report results |


## Services

| Service                            | Provider          | What it answers                                    | Skill                                       | MCP                                    | Status     | Date         |
| ---------------------------------- | ----------------- | -------------------------------------------------- | ------------------------------------------- | -------------------------------------- | ---------- | ------------ |
| [SweFreq](https://swefreq.nbis.se) | NBIS / SciLifeLab | How common is a variant in Swedes (SweGen, ACpop)? | [`skills/swefreq`](skills/swefreq/SKILL.md) | [`MCP/swefreq`](MCP/swefreq/README.md) | developing | Nov 29, 2026 |
| more                               | more              | more                                               | more                                        | more                                   |            |              |

More services will be added.

## Layout

```
skills/<service>/          One Skill per service (Agent Skills format)
MCP/<service>/             One MCP server per service
evals/                     Evaluation dataset
```

## Using a Skill

- Step 1: Download the skill of interest, compress them into .zip file
- Step 2: Install the skill (.zip) to the agent

## Using an MCP server
(to be filled)
## Adding a service

(more instruction later)

