# Agent memory metrics

Offline replay used the gateway's estimated input tokens in both arms.
Selective recall saved **1,335,667** briefing input tokens (about **$2.67** at the repo's configured input rate). No model charges were incurred.
The ±20% band relative to day 10 was **missed on days 14, 19, 20, 25, 26, 27, 34, 35, 40, 43, 45, 47, 51, 52, 57, 58, 59**. The claim sets and fact sheets **matched** on days 10, 20, 30, 40 and 60.

![Estimated input tokens over the replay](../token_curve.png)

## Briefing

| Replay day | Selective recall | Full history |
| --- | ---: | ---: |
| 1 | 329 | 322 |
| 2 | 539 | 2,283 |
| 3 | 408 | 3,967 |
| 4 | 408 | 4,057 |
| 5 | 421 | 4,160 |
| 6 | 430 | 5,021 |
| 7 | 437 | 5,526 |
| 8 | 437 | 5,616 |
| 9 | 599 | 7,436 |
| 10 | 481 | 7,962 |
| 11 | 488 | 8,509 |
| 12 | 488 | 8,714 |
| 13 | 501 | 8,926 |
| 14 | 624 | 9,662 |
| 15 | 510 | 10,345 |
| 16 | 525 | 11,317 |
| 17 | 532 | 12,584 |
| 18 | 545 | 12,686 |
| 19 | 663 | 12,908 |
| 20 | 658 | 13,592 |
| 21 | 532 | 14,934 |
| 22 | 532 | 15,290 |
| 23 | 532 | 18,646 |
| 24 | 532 | 19,559 |
| 25 | 660 | 19,777 |
| 26 | 664 | 20,453 |
| 27 | 659 | 21,534 |
| 28 | 532 | 22,816 |
| 29 | 532 | 23,204 |
| 30 | 532 | 24,049 |
| 31 | 532 | 24,787 |
| 32 | 545 | 24,889 |
| 33 | 532 | 25,432 |
| 34 | 661 | 26,006 |
| 35 | 671 | 26,343 |
| 36 | 532 | 26,692 |
| 37 | 532 | 27,935 |
| 38 | 532 | 28,597 |
| 39 | 532 | 28,802 |
| 40 | 785 | 29,255 |
| 41 | 554 | 30,355 |
| 42 | 554 | 30,770 |
| 43 | 700 | 31,474 |
| 44 | 554 | 31,808 |
| 45 | 683 | 33,121 |
| 46 | 567 | 33,231 |
| 47 | 821 | 33,596 |
| 48 | 554 | 33,941 |
| 49 | 554 | 36,783 |
| 50 | 554 | 38,120 |
| 51 | 693 | 39,643 |
| 52 | 688 | 40,215 |
| 53 | 552 | 40,312 |
| 54 | 552 | 40,410 |
| 55 | 552 | 40,507 |
| 56 | 550 | 40,878 |
| 57 | 691 | 41,366 |
| 58 | 689 | 42,441 |
| 59 | 685 | 42,943 |
| 60 | 550 | 43,041 |

## Q&A

| Replay day | Selective recall | Full history |
| --- | ---: | ---: |
| 10 | 951 | 8,432 |
| 20 | 490 | 13,424 |
| 30 | 1,002 | 24,520 |
| 40 | 491 | 28,961 |
| 60 | 1,012 | 43,503 |

## Memory ablation

| Measure | With memory | Without event or decision recall and alert suppression |
| --- | ---: | ---: |
| Alerts | 21 | 33 |
| Repeated Same Tier Alerts | 13 | 28 |
| Hitl Memory Resolutions | 0 | 0 |

The offline replay used the committed archive. The GDELT news snapshot was absent. The template and Q&A metrics are in the JSON results. The online comparison needs a key or recorded cache.
