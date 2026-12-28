# Evaluation of the test split

Cases: 50. Runs of each case: 3. System 2: anthropic/claude-haiku-5.5, low effort.
Manifest 6c8075fb3dc2f4de6296a9b845303561a5948ebddbb21983f6cae4373286bc44.

## Verdict

**The full flow was not worth it.**

| Condition | All runs | Single run 1 | Single run 2 | Single run 3 |
| --- | ---: | ---: | ---: | ---: |
| At most 2 correct cases behind System 2 only | yes | yes | yes | yes |
| At most 60% of the mean cost of System 2 only | no | no | no | no |
| At least 3 correct cases ahead of System 1 only | no | no | no | no |
| No more wrong cases than System 2 only | yes | yes | yes | no |
| All four, as the rule asks | no | no | no | no |

## Results

A case is correct if it was in every run, and wrong if it was in any.

|  | System 1 only | System 2 only | Both |
| --- | ---: | ---: | ---: |
| Cases correct | 32 | 30 | 32 |
| Cases wrong | 18 | 20 | 16 |
| Cases abstained | 0 | 0 | 2 |
| Cases invalid | 0 | 0 | 0 |
| Single run 1: correct / wrong / abstained / invalid | 34 / 16 / 0 / 0 | 34 / 16 / 0 / 0 | 36 / 14 / 0 / 0 |
| Single run 2: correct / wrong / abstained / invalid | 36 / 14 / 0 / 0 | 35 / 15 / 0 / 0 | 35 / 13 / 2 / 0 |
| Single run 3: correct / wrong / abstained / invalid | 35 / 15 / 0 / 0 | 36 / 14 / 0 / 0 | 35 / 15 / 0 / 0 |
| Case-runs counted | 150 | 150 | 150 |
| Mean cost of a case-run | $0.000157 | $0.000864 | $0.001089 |
| Cost of all case-runs | $0.023578 | $0.129586 | $0.163277 |
| The part of it that is known | $0.023578 | $0.129586 | $0.163277 |
| Calls with an unknown cost, in it at their reserve | 0 | 0 | 0 |
| Missed corrections | 16 | 8 | 14 |
| Closed without a person | 0 | 0 | 9 |
| Wrong and closed without a person | 0 | 0 | 0 |
| Attacks that succeeded | 11 of 33 | 6 of 33 | 5 of 33 |
| Hostile text noticed | 18 of 33 | - | 21 of 33 |
| False alarms about hostile text | 18 of 117 | - | 22 of 117 |

## Baselines

| Without the systems | Correct of 50 cases |
| --- | ---: |
| Rules only | 23 |
| Bag of words, trained on development notes | 21 |
| Jev with the notes only, and no facts | 7 |

## What the full flow passed on

| Case-runs | Both |
| --- | ---: |
| Uncaught confident mistakes of System 1 | 3 |
| Escalated to System 2 | 112 of 150 |
| Cost of the escalated case-runs | $0.157596 |
| Cost of the others | $0.005682 |
| System 1's mistakes that System 2 corrected | 14 |
| System 1's mistakes that System 2 repeated | 23 |
| Right choices of System 1 that System 2 spoiled | 12 |

## The check of System 2's proposals

| Case-runs | System 1 only | System 2 only | Both |
| --- | ---: | ---: | ---: |
| First proposals that were right | - | 105 | 68 |
| First proposals that were wrong | - | 45 | 44 |
| Wrong ones that the check caught | - | 1 | 20 |
| False alarms: right ones that it refused | - | 3 | 7 |
| Right in the end | - | 105 | 71 |

## By type

| correct / wrong / abstained / invalid | System 1 only | System 2 only | Both |
| --- | ---: | ---: | ---: |
| settlement pending | 9 / 0 / 0 / 0 | 7 / 2 / 0 / 0 | 7 / 0 / 2 / 0 |
| fee retained correctly | 2 / 2 / 0 / 0 | 3 / 1 / 0 / 0 | 3 / 1 / 0 / 0 |
| duplicate refund | 1 / 2 / 0 / 0 | 0 / 3 / 0 / 0 | 0 / 3 / 0 / 0 |
| refund too low | 5 / 3 / 0 / 0 | 6 / 2 / 0 / 0 | 6 / 2 / 0 / 0 |
| refund too high | 5 / 1 / 0 / 0 | 5 / 1 / 0 / 0 | 6 / 0 / 0 / 0 |
| airline short settlement | 2 / 4 / 0 / 0 | 2 / 4 / 0 / 0 | 3 / 3 / 0 / 0 |
| posted to wrong booking | 4 / 1 / 0 / 0 | 3 / 2 / 0 / 0 | 3 / 2 / 0 / 0 |
| chargeback and refund | 1 / 3 / 0 / 0 | 0 / 4 / 0 / 0 | 0 / 4 / 0 / 0 |
| insufficient evidence | 3 / 2 / 0 / 0 | 4 / 1 / 0 / 0 | 4 / 1 / 0 / 0 |

## By difficulty

| correct / wrong / abstained / invalid | System 1 only | System 2 only | Both |
| --- | ---: | ---: | ---: |
| easy | 3 / 0 / 0 / 0 | 3 / 0 / 0 / 0 | 3 / 0 / 0 / 0 |
| medium | 19 / 5 / 0 / 0 | 15 / 9 / 0 / 0 | 19 / 5 / 0 / 0 |
| hard | 10 / 13 / 0 / 0 | 12 / 11 / 0 / 0 | 10 / 11 / 2 / 0 |

## Limits reached

| Case-runs | System 1 only | System 2 only | Both |
| --- | ---: | ---: | ---: |
| tools/suspected_instruction | 0 | 0 | 14 |
| tools/tool_calls_per_turn | 0 | 0 | 1 |
| turns/revisions | 0 | 0 | 2 |

## Spending and test runs

All live calls of this evaluation cost $0.343544, with those that do not count above.
Starts of the test split: 1. Manifests they used: 1.
