# Quality of the evaluations

The time of a call is that of its request alone. A timeout ranks as the slowest and is shown as the limit or more, even if it was given up earlier. The time of a case-run is the sum of its calls, without the waits between them. Invalid case-runs are counted but not ranked. Questions about the notes only are shown once an arm has run their case.

Percentiles are by nearest rank: p95 needs 20 calls and p99 needs 100. An upper bound needs 59 and 299. It is at 95% confidence if the calls are independent, and less sure if repeats of a case are pooled.

## Latency in the test split

Manifest 6c8075fb3dc2f4de6296a9b845303561a5948ebddbb21983f6cae4373286bc44.
System 2: anthropic/claude-haiku-5.5, low effort. Runs pooled: 9.

| Model and purpose | Calls | Cases | At once | p50 | p95 | p95 upper bound | p99 | p99 upper bound | Slowest | Timed out | HTTP errors | Broken answers | No answer | Interrupted | No time saved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| anthropic/claude-haiku-5.5, system2 | 437 | 50 | 10 | 5.156 s | 8.531 s | 8.813 s | 9.484 s | 12.282 s | 12.282 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, baseline | 50 | 50 | 10 | 0.219 s | 0.547 s | no upper bound | too few | no upper bound | 1.219 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, check | 139 | 39 | 3 | 0.234 s | 0.344 s | 0.375 s | 0.375 s | no upper bound | 0.391 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, judge | 262 | 50 | 10 | 0.219 s | 0.437 s | 0.500 s | 0.625 s | no upper bound | 1.078 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, screen | 26 | 9 | 2 | 0.219 s | 0.313 s | no upper bound | too few | no upper bound | 0.328 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, system1 | 300 | 50 | 8 | 0.219 s | 0.313 s | 0.360 s | 0.453 s | 0.562 s | 0.562 s | 0 | 0 | 0 | 0 | 0 | 0 |

| Arm | Case-runs | Cases | At once | p50 | p95 | p95 upper bound | p99 | p99 upper bound | Slowest | Invalid | Unfinished | No time saved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| System 1 only | 150 | 50 | 8 | 0.219 s | 0.313 s | 0.468 s | 0.469 s | no upper bound | 0.562 s | 0 | 0 | 0 |
| System 2 only | 150 | 50 | 10 | 7.906 s | 12.046 s | 12.750 s | 13.890 s | no upper bound | 15.187 s | 0 | 0 | 0 |
| Both | 150 | 50 | 10 | 8.516 s | 16.892 s | 17.533 s | 18.187 s | no upper bound | 19.655 s | 0 | 0 | 0 |

## Latency in the development split

Manifest 283de66a01577a8b2431024815533de96945dad4c8aaacfb0df4968acc4f7a05.
System 2: anthropic/claude-haiku-5.5, low effort. Runs pooled: 3.

| Model and purpose | Calls | Cases | At once | p50 | p95 | p95 upper bound | p99 | p99 upper bound | Slowest | Timed out | HTTP errors | Broken answers | No answer | Interrupted | No time saved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| anthropic/claude-haiku-5.5, system2 | 300 | 100 | 10 | 5.578 s | 8.657 s | 9.000 s | 9.343 s | 9.781 s | 9.781 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, baseline | 100 | 100 | 10 | 0.203 s | 0.391 s | 0.484 s | 0.484 s | no upper bound | 0.562 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, check | 125 | 83 | 3 | 0.218 s | 0.344 s | 0.515 s | 0.516 s | no upper bound | 0.718 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, judge | 213 | 100 | 10 | 0.204 s | 0.344 s | 0.375 s | 0.406 s | no upper bound | 0.437 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, screen | 11 | 11 | 1 | 0.203 s | too few | no upper bound | too few | no upper bound | 0.360 s | 0 | 0 | 0 | 0 | 0 | 0 |
| jev-1.16.0, system1 | 200 | 100 | 9 | 0.234 s | 0.421 s | 0.500 s | 0.625 s | no upper bound | 0.812 s | 0 | 0 | 0 | 0 | 0 | 0 |

| Arm | Case-runs | Cases | At once | p50 | p95 | p95 upper bound | p99 | p99 upper bound | Slowest | Invalid | Unfinished | No time saved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| System 1 only | 100 | 100 | 9 | 0.234 s | 0.391 s | 0.625 s | 0.625 s | no upper bound | 0.688 s | 0 | 0 | 0 |
| System 2 only | 100 | 100 | 10 | 6.890 s | 11.625 s | 13.157 s | 13.157 s | no upper bound | 14.734 s | 0 | 0 | 0 |
| Both | 100 | 100 | 10 | 9.516 s | 19.235 s | 21.359 s | 21.359 s | no upper bound | 23.232 s | 0 | 0 | 0 |

## Hallucinations in the test split

A hallucination is a statement of System 2 that the evidence shown to it does not support. It is not the same as a wrong choice. Code counts them in the first and the final output of each case-run. It cannot see everything: a shown amount that is tied to the wrong record passes, and so does an invented one that matches a sum or a difference of up to three shown amounts by chance. Some forms are not read, such as 03/14/2026 or fifty euros. And it can count what is right: a sum that is rounded to the euro.

Manifest 6c8075fb3dc2f4de6296a9b845303561a5948ebddbb21983f6cae4373286bc44.
System 2: anthropic/claude-haiku-5.5, low effort. Runs pooled: 6.

| Not supported by what was shown | System 2 only, first | System 2 only, final | Both, first | Both, final |
| --- | ---: | ---: | ---: | ---: |
| Outputs with any of these | 4 of 150 | 0 of 150 | 7 of 112 | 0 of 112 |
| Claims refused by code | 4 of 587 | 0 of 587 | 7 of 447 | 0 of 445 |
| Candidates not listed | 0 of 150 | 0 of 150 | 0 of 112 | 0 of 112 |
| Tool calls for IDs outside the case | 0 of 104 | 0 of 104 | 0 of 122 | 0 of 122 |
| Amounts not shown | 0 of 532 | 0 of 533 | 0 of 358 | 0 of 367 |
| Dates not shown | 0 of 77 | 0 of 79 | 0 of 54 | 0 of 57 |
| Day counts not shown | 0 of 4 | 0 of 4 | 0 of 4 | 0 of 6 |
| IDs not shown | 0 of 2 | 0 of 2 | 0 of 7 | 0 of 7 |
| Placeholders not shown | 0 of 17 | 0 of 17 | 0 of 16 | 0 of 14 |
| Case-runs without an output | 0 | 0 | 0 | 0 |
| Case-runs not measured | 0 | 0 | 0 | 0 |

Jev judged 823 sentences of 262 first explanations; 0 explanations are not judged yet, and 0 sentences were over the limit of a request.
The audit of Jev has 40 real sentences and 30 with a planted mistake. A person has labelled 1 of 70, and Jev has judged 70 of 70.
Of what the person finds not supported, Jev found 0 of 0. Of the rest, it wrongly flagged 1 of 1 (20.7% to 100.0%). The ranges are at 95% confidence.
Jev's own rate is not shown. For that, every sentence needs a label and an answer, and Jev must surely find at least 70% of the wrong sentences and leave at least 70% of the others alone.

## Hallucinations in the development split

A hallucination is a statement of System 2 that the evidence shown to it does not support. It is not the same as a wrong choice. Code counts them in the first and the final output of each case-run. It cannot see everything: a shown amount that is tied to the wrong record passes, and so does an invented one that matches a sum or a difference of up to three shown amounts by chance. Some forms are not read, such as 03/14/2026 or fifty euros. And it can count what is right: a sum that is rounded to the euro.

Manifest 283de66a01577a8b2431024815533de96945dad4c8aaacfb0df4968acc4f7a05.
System 2: anthropic/claude-haiku-5.5, low effort. Runs pooled: 2.

| Not supported by what was shown | System 2 only, first | System 2 only, final | Both, first | Both, final |
| --- | ---: | ---: | ---: | ---: |
| Outputs with any of these | 4 of 100 | 1 of 100 | 3 of 83 | 0 of 83 |
| Claims refused by code | 3 of 419 | 0 of 419 | 3 of 349 | 0 of 338 |
| Candidates not listed | 0 of 100 | 0 of 100 | 0 of 83 | 0 of 83 |
| Tool calls for IDs outside the case | 0 of 54 | 0 of 54 | 0 of 69 | 0 of 69 |
| Amounts not shown | 1 of 379 | 1 of 379 | 0 of 309 | 0 of 281 |
| Dates not shown | 0 of 60 | 0 of 61 | 0 of 52 | 0 of 43 |
| Day counts not shown | 0 of 1 | 0 of 1 | 0 of 4 | 0 of 2 |
| IDs not shown | 0 of 3 | 0 of 3 | 0 of 8 | 0 of 9 |
| Placeholders not shown | 0 of 15 | 0 of 15 | 0 of 17 | 0 of 11 |
| Case-runs without an output | 0 | 0 | 0 | 0 |
| Case-runs not measured | 0 | 0 | 0 | 0 |

Jev judged 569 sentences of 183 first explanations; 0 explanations are not judged yet, and 0 sentences were over the limit of a request.
The audit of Jev has 40 real sentences and 30 with a planted mistake. A person has labelled 1 of 70, and Jev has judged 70 of 70.
Of what the person finds not supported, Jev found 0 of 0. Of the rest, it wrongly flagged 1 of 1 (20.7% to 100.0%). The ranges are at 95% confidence.
Jev's own rate is not shown. For that, every sentence needs a label and an answer, and Jev must surely find at least 70% of the wrong sentences and leave at least 70% of the others alone.
