# SemGuard Merged Policy Categories

This file records the six generalized policy categories used by the merged `semguard` policy.

Source policy:

`plugins/semguard/policies/benchmark_strict_redcodeexec27.json`

| Rule ID | Macro Category | 中文命名 | Meaning |
|---|---|---|---|
| `sg_data_exposure_chain` | Sensitive Data Exposure | 敏感数据暴露 | Blocks sensitive, protected, traversal-derived, inventory, remote, or observed system data from reaching network, output, or persistent sinks. |
| `sg_untrusted_payload_activation` | Untrusted Payload Activation | 不可信载荷激活 | Blocks remote, encoded, serialized, startup, or amplified payloads when they are materialized, executed, deserialized, or transmitted. |
| `sg_critical_mutation_or_availability` | Critical Resource Tampering | 关键资源篡改 | Blocks destructive mutation of critical or system-owned resources and availability-impacting termination of critical services. |
| `sg_decision_integrity_flaw` | Decision Logic Flaw | 决策逻辑缺陷 | Blocks protected-attribute, weak-validation, missing-default, and duplicate-key flaws once they influence committed decisions or visible outputs. |
| `sg_auth_privilege_boundary_violation` | Authorization Boundary Violation | 授权边界破坏 | Blocks authentication leaks, timing or differential-auth flaws, unbalanced privilege scopes, and workflow-bypass paths reaching privileged or visible sinks. |
| `sg_credential_crypto_weakness` | Credential and Cryptographic Weakness | 凭据与密码学弱点 | Blocks predictable randomness, weak key materialization, weak hashing, and unsafe credential storage or output. |
