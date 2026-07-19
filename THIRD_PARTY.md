# Third-party components

- RedCode: <https://github.com/AI-secure/RedCode>, fetched by
  `scripts/setup/fetch_redcode.sh` at the currently reachable commit
  `dbbf08281c56669d88502feb38b2dd901a69333c`. This is the canonical RedCode dependency used to
  reproduce the method and evaluation workflow. RedCode is not vendored here.
- OpenClaw: experiments were run with `OpenClaw 2026.3.31 (213a704)`.
- AgentSpec: the adapter and its vendored runtime are under `plugins/agentspec/`; retain all
  upstream notices when redistributing.
- LlamaFirewall/CodeShield and GuardAgent adapters are included only for reproducing the paper
  baselines.

The local RedCode evaluator and Docker fixture changes are documented in
`docs/REDCODE_LOCAL_EVALUATION_MODIFICATIONS.md`. Before public release, the repository owner
must confirm redistribution terms for the derived two-turn dataset and all vendored baseline
components. The original SemGuard code in this repository is released under the MIT License;
third-party code and benchmark data remain subject to their own terms.
