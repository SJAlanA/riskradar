# Agent memory metrics

Offline replay used the gateway's estimated input tokens in both arms.
Selective recall saved **15,488,159** briefing input tokens (about **$30.98** at the repo's configured input rate). No model charges were incurred.
The ±20% band relative to day 10 was **missed on days 11, 12, 15, 16, 18, 19, 23, 25, 26, 28, 29, 30, 32, 33, 37, 39, 43, 48, 51, 53, 58**. The claim sets and fact sheets **differed** on days 10, 20, 30, 40 and 60.

![Estimated input tokens over the replay](../token_curve.png)

## Briefing

| Replay day | Selective recall | Full history |
| --- | ---: | ---: |
| 1 | 1,094 | 12,549 |
| 2 | 782 | 19,114 |
| 3 | 642 | 25,821 |
| 4 | 699 | 31,825 |
| 5 | 536 | 35,364 |
| 6 | 937 | 47,161 |
| 7 | 824 | 61,857 |
| 8 | 698 | 72,591 |
| 9 | 687 | 84,787 |
| 10 | 841 | 100,633 |
| 11 | 658 | 110,738 |
| 12 | 538 | 119,801 |
| 13 | 930 | 131,380 |
| 14 | 696 | 138,463 |
| 15 | 572 | 145,505 |
| 16 | 650 | 150,430 |
| 17 | 917 | 159,309 |
| 18 | 553 | 161,176 |
| 19 | 583 | 165,631 |
| 20 | 825 | 170,999 |
| 21 | 686 | 175,843 |
| 22 | 775 | 182,549 |
| 23 | 650 | 190,942 |
| 24 | 919 | 200,797 |
| 25 | 654 | 212,350 |
| 26 | 652 | 220,951 |
| 27 | 999 | 233,484 |
| 28 | 623 | 240,048 |
| 29 | 568 | 246,897 |
| 30 | 628 | 253,746 |
| 31 | 862 | 263,436 |
| 32 | 568 | 266,187 |
| 33 | 606 | 268,224 |
| 34 | 957 | 273,761 |
| 35 | 784 | 279,366 |
| 36 | 749 | 287,295 |
| 37 | 604 | 295,250 |
| 38 | 967 | 302,267 |
| 39 | 652 | 309,920 |
| 40 | 738 | 315,033 |
| 41 | 845 | 328,158 |
| 42 | 850 | 340,318 |
| 43 | 1,149 | 352,878 |
| 44 | 832 | 366,097 |
| 45 | 831 | 379,081 |
| 46 | 681 | 388,517 |
| 47 | 863 | 398,629 |
| 48 | 1,054 | 411,716 |
| 49 | 719 | 423,000 |
| 50 | 760 | 433,462 |
| 51 | 658 | 444,112 |
| 52 | 830 | 453,569 |
| 53 | 629 | 458,924 |
| 54 | 703 | 463,927 |
| 55 | 884 | 470,613 |
| 56 | 972 | 478,530 |
| 57 | 770 | 485,600 |
| 58 | 650 | 493,748 |
| 59 | 812 | 498,384 |
| 60 | 690 | 500,901 |

## Q&A

| Replay day | Selective recall | Full history |
| --- | ---: | ---: |
| 10 | 1,009 | 100,801 |
| 20 | 498 | 170,672 |
| 30 | 1,006 | 254,124 |
| 40 | 543 | 314,838 |
| 60 | 1,075 | 501,286 |

## Memory ablation

| Measure | With memory | Without event or decision recall and alert suppression |
| --- | ---: | ---: |
| Alerts | 29 | 76 |
| Repeated Same Tier Alerts | 12 | 68 |
| Hitl Memory Resolutions | 9 | 0 |

The offline replay used the committed archive, including the GDELT news snapshot. The template and Q&A metrics are in the JSON results. The online comparison needs an API key (`make metrics-online`).
