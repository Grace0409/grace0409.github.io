## Evaluations

| job | trials | pass rate | no_sub | wrong | mean tokens | mean steps | mean s | policy $ |
|---|---|---|---|---|---|---|---|---|
| base | 90 | 0.811 | 15 | 2 | 27065 | 7.1 | 27.3 | 3.16 |
| heldout_base2 | 90 | 0.789 | 14 | 4 | 23879 | 6.8 | 29.3 | 2.86 |
| heldout_base_heldout | 60 | 0.917 | 5 | 0 | 15822 | 6.2 | 20.5 | 1.22 |
| heldout_champ_evolve_k2 | 90 | 0.856 | 0 | 13 | 34127 | 5.8 | 29.8 | 3.82 |
| heldout_champ_k4 | 120 | 0.925 | 0 | 9 | 19687 | 5.1 | 20.5 | 2.92 |
| heldout_h0_k4 | 120 | 0.858 | 15 | 2 | 17966 | 6.5 | 21.1 | 2.74 |
| r0A | 90 | 0.856 | 1 | 11 | 29360 | 5.5 | 31.4 | 3.40 |
| r0A_smoke | 2 | 1.000 | 0 | 0 | 3266 | 2.0 | 3.9 | 0.01 |
| r0B | 90 | 0.833 | 0 | 15 | 27519 | 5.7 | 25.3 | 3.15 |
| r0B_smoke | 2 | 1.000 | 0 | 0 | 2929 | 2.0 | 3.5 | 0.01 |
| r1A | 90 | 0.844 | 0 | 14 | 30424 | 5.6 | 23.4 | 3.37 |
| r1A_smoke | 2 | 1.000 | 0 | 0 | 3725 | 2.0 | 3.9 | 0.01 |
| r1B | 90 | 0.833 | 0 | 14 | 30205 | 6.0 | 26.7 | 3.41 |
| r1B_smoke | 2 | 1.000 | 0 | 0 | 3548 | 2.0 | 3.5 | 0.01 |
| r2A | 90 | 0.867 | 0 | 11 | 25977 | 5.4 | 24.4 | 2.94 |
| r2A_smoke | 2 | 1.000 | 0 | 0 | 3414 | 2.0 | 3.6 | 0.01 |
| r2B | 90 | 0.900 | 0 | 9 | 29906 | 5.6 | 27.0 | 3.38 |
| r2B_smoke | 2 | 1.000 | 0 | 0 | 4082 | 2.0 | 3.8 | 0.01 |
| r3A | 90 | 0.844 | 0 | 14 | 33582 | 5.9 | 30.1 | 3.79 |
| r3A_smoke | 2 | 1.000 | 0 | 0 | 4029 | 2.0 | 3.8 | 0.01 |
| r3B | 90 | 0.878 | 0 | 11 | 32106 | 5.6 | 28.9 | 3.60 |
| r3B_smoke | 2 | 1.000 | 0 | 0 | 5704 | 2.5 | 5.0 | 0.01 |
| r4A | 90 | 0.900 | 0 | 9 | 26915 | 5.5 | 20.8 | 2.99 |
| r4A_smoke | 2 | 1.000 | 0 | 0 | 4538 | 2.0 | 4.2 | 0.01 |
| r4B | 90 | 0.933 | 0 | 6 | 27936 | 5.4 | 21.9 | 3.10 |
| r4B_smoke | 2 | 1.000 | 0 | 0 | 4124 | 2.0 | 4.0 | 0.01 |
| r5A | 90 | 0.856 | 0 | 13 | 29346 | 5.7 | 24.4 | 3.25 |
| r5A_smoke | 2 | 1.000 | 0 | 0 | 4484 | 2.0 | 3.7 | 0.01 |
| r6A | 90 | 0.889 | 0 | 9 | 28801 | 5.6 | 26.0 | 3.20 |
| r6A_smoke | 2 | 1.000 | 0 | 0 | 4452 | 2.0 | 4.0 | 0.01 |
| r6B | 90 | 0.878 | 0 | 11 | 30255 | 5.5 | 23.7 | 3.37 |
| r6B_smoke | 2 | 1.000 | 0 | 0 | 4136 | 2.0 | 4.0 | 0.01 |
| r7A | 90 | 0.889 | 0 | 10 | 28375 | 5.6 | 24.0 | 3.12 |
| r7A_smoke | 2 | 1.000 | 0 | 0 | 4697 | 2.0 | 4.0 | 0.01 |
| r7B | 90 | 0.889 | 0 | 10 | 31541 | 5.8 | 26.0 | 3.50 |
| r7B_smoke | 2 | 1.000 | 0 | 0 | 4050 | 2.0 | 3.8 | 0.01 |

## History

| t | variant | components | S | dS | dC | outcome |
|---|---|---|---|---|---|---|
| 0 | - | - | 0.811 | - | - | BASELINE |
| 0 | A | control_flow,output_plumbing,prompt | 0.856 | +0.044 | +0.085 | ACCEPTED |
| 0 | B | control_flow,output_plumbing,prompt | 0.833 | +0.022 | +0.017 | REJECTED |
| 1 | A | control_flow,output_plumbing | 0.844 | -0.011 | +0.036 | REJECTED |
| 1 | B | context_mgmt,control_flow,prompt | 0.833 | -0.022 | +0.029 | REJECTED |
| 2 | A | output_plumbing,prompt | 0.867 | +0.011 | -0.115 | LOST |
| 2 | B | control_flow,output_plumbing | 0.900 | +0.044 | +0.019 | ACCEPTED |
| 3 | A | control_flow,output_plumbing | 0.844 | -0.056 | +0.123 | REJECTED |
| 3 | B | control_flow | 0.878 | -0.022 | +0.074 | REJECTED |
| 4 | A | skill | 0.900 | +0.000 | -0.100 | LOST |
| 4 | B | skill | 0.933 | +0.033 | -0.066 | ACCEPTED |
| 5 | A | skill | 0.856 | -0.078 | +0.050 | REJECTED |
| 5 | B | client_tool,skill | - | - | - | critic_reject |
| 6 | A | client_tool | 0.889 | -0.044 | +0.031 | REJECTED |
| 6 | B | subagent | 0.878 | -0.056 | +0.083 | REJECTED |
| 7 | A | memory | 0.889 | -0.044 | +0.016 | REJECTED |
| 7 | B | memory | 0.889 | -0.044 | +0.129 | REJECTED |

## Held-out paired (H0 vs champion)

tasks 30, mean diff +0.067, 95% CI [+0.000, +0.158], better 4 / worse 1 / same 25, sign test p=0.375

search $66.69, policy $66.45
round seconds {'0': 1877, '1': 1556, '2': 1579, '3': 1471, '4': 1037, '5': 1364, '6': 1553, '7': 1609}
search usage {"claude-opus-5-5": {"calls": 882, "input": 12501658, "output": 716310, "cache_read": 807260, "fallback": 0, "usd": 64.494284}, "claude-opus-4-8": {"calls": 131, "input": 391810, "output": 9389, "cache_read": 0, "fallback": 131, "usd": 2.193775}}
stop reasons {'None': 43, 'end_turn': 968, 'max_tokens': 2}