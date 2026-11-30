# Evaluation results

## Clustering

Method: pipeline/cluster.py grouping over all 156 frozen articles; 100 hand-labeled pairs (20 yes / 80 no); bands HIGH >= 0.7, LOW >= 0.5, chosen a priori, not tuned on this set. A pair counts as "same" if both articles land in the same story.

### How evaluation shaped the design

Strict guard (current): every pair in a story must be >= LOW. A looser guard (every article >= LOW to the story's main, most central, article) was tried after the first evaluation and rejected: it tied overall but broke a direct 0.728 match, and for this app a wrong merge is worse than a missed one (docs/design_decisions.md). Label corrections by the labeler after re-checking: rows 2, 30 and 63 yes -> no (see README.md). "Corrected labels" rows score the same predictions against the current labels. These pairs informed those decisions, so they are not a clean held-out test; see the held-out plan in README.md.

| Version | TP | FP | FN | TN | Precision | Recall | F1 | Accuracy |
|---|---|---|---|---|---|---|---|---|
| First evaluation, LLM off, labels as first reported | 14 | 0 | 9 | 77 | 1.00 | 0.61 | 0.76 | 0.91 |
| First evaluation, LLM on, labels as first reported | 17 | 0 | 6 | 77 | 1.00 | 0.74 | 0.85 | 0.94 |
| Rejected looser guard, LLM off, corrected labels | 14 | 0 | 6 | 80 | 1.00 | 0.70 | 0.82 | 0.94 |
| Rejected looser guard, LLM on, corrected labels | 17 | 0 | 3 | 80 | 1.00 | 0.85 | 0.92 | 0.97 |
| **Current (strict guard), LLM off**, corrected labels | 14 | 0 | 6 | 80 | 1.00 | 0.70 | 0.82 | 0.94 |
| **Current (strict guard), LLM on**, corrected labels | 17 | 0 | 3 | 80 | 1.00 | 0.85 | 0.92 | 0.97 |

### Current version (strict guard)

The LLM-on numbers come from the first live run (same rule; not re-run, to avoid new API calls). That run predates split logging, so its guard splits are not listed.

| Version | TP | FP | FN | TN | Precision | Recall | F1 | Accuracy |
|---|---|---|---|---|---|---|---|---|
| LLM check off | 14 | 0 | 6 | 80 | 1.00 | 0.70 | 0.82 | 0.94 |
| LLM check on | 17 | 0 | 3 | 80 | 1.00 | 0.85 | 0.92 | 0.97 |

Labeled pairs per similarity band (label yes / no):

| Band | Pairs | yes | no |
|---|---|---|---|
| high | 14 | 14 | 0 |
| borderline | 13 | 6 | 7 |
| low | 73 | 0 | 73 |

LLM-on run (claude-haiku-5-5, run_id `eval-cluster-20261130T210738Z`): 116 borderline pairs asked (cap 200), 11 merged, 0 failed, 6 articles split off by the chaining guard; 41812 input + 10640 output tokens, est. $0.0095. Labeled borderline pairs with an LLM verdict: 12 of 13.

Run dates: off 2026-11-30T21:05:41+00:00, on 2026-11-30T21:07:38+00:00

### Wrong pairs, LLM check off: FP (0)

- none

### Wrong pairs, LLM check off: FN (6)

- The Hill: "Jennings: 2028 hopefuls like Vance, Rubio should resign from Trump administration" / HuffPost: "Scott Jennings Delivers Blunt 2028 Advice To JD Vance And Marco Rubio: 'I Will Say This...'" (cos 0.583, borderline, label yes) LLM: not asked
- The Guardian: "Burnham urges Channel 4 to listen to Huw Edwards documentary critics before taking decision on airing – as it happened" / BBC News: "PM says Channel 4 must 'listen carefully' to abuse victims over Huw Edwards film" (cos 0.668, borderline, label yes) LLM: not asked
- BBC News: "Spain's right wing seeks coalition as PM resigns as party leader over election loss" / Fox News: "Spain's shift to the right sets the stage for Europe's 2027 election battles" (cos 0.628, borderline, label yes) LLM: not asked
- BBC News: "Watch: Melania Trump unveils White House Christmas decorations" / The Hill: "Watch live: Melania Trump hosts foster children, military families at White House" (cos 0.608, borderline, label yes) LLM: not asked
- The New York Times: "Jensen Huang in the Hot Seat" / NewsNation: "Jensen Huang will now testify in classified interview" (cos 0.506, borderline, label yes) LLM: not asked
- Wall Street Journal: "Opinion | Nvidia and Failing U.S. Export Controls" / NBC News: "Nvidia to restrict foreign chip buyers, as Anthropic CEO calls for export controls" (cos 0.692, borderline, label yes) LLM: not asked

### Wrong pairs, LLM check on: FP (0)

- none

### Wrong pairs, LLM check on: FN (3)

- The New York Times: "Spain Swings Right, and Europe Wonders if a Wave Is Building" / NBC News: "Spain’s right triumphs, cheering Trump and sending shock waves across Europe" (cos 0.748, high, label yes)
- BBC News: "Watch: Melania Trump unveils White House Christmas decorations" / The Hill: "Watch live: Melania Trump hosts foster children, military families at White House" (cos 0.608, borderline, label yes) LLM: different: Article A covers the unveiling of White House Christmas decorations, while Article B covers a separate event where Melania Trump hosted foster children and military families for holiday activities.
- The New York Times: "Jensen Huang in the Hot Seat" / NewsNation: "Jensen Huang will now testify in classified interview" (cos 0.506, borderline, label yes) LLM: same: Both articles concern Nvidia CEO Jensen Huang's upcoming congressional testimony about advanced chips reaching China, with Article B reporting a change to the format of the same scheduled closed-door testimony.

### Fixed by the LLM check (4)

- The Hill: "Jennings: 2028 hopefuls like Vance, Rubio should resign from Trump administration" / HuffPost: "Scott Jennings Delivers Blunt 2028 Advice To JD Vance And Marco Rubio: 'I Will Say This...'" (cos 0.583, borderline, label yes) LLM: same: Both articles report on Scott Jennings' same comments suggesting 2028 hopefuls like Vance and Rubio should resign from the Trump administration to run.
- The Guardian: "Burnham urges Channel 4 to listen to Huw Edwards documentary critics before taking decision on airing – as it happened" / BBC News: "PM says Channel 4 must 'listen carefully' to abuse victims over Huw Edwards film" (cos 0.668, borderline, label yes) LLM: same: Both articles cover Andy Burnham's comments urging Channel 4 to listen to critics and victims before deciding whether to air the Huw Edwards documentary, likely made during the same committee appearance.
- BBC News: "Spain's right wing seeks coalition as PM resigns as party leader over election loss" / Fox News: "Spain's shift to the right sets the stage for Europe's 2027 election battles" (cos 0.628, borderline, label yes) LLM: not asked
- Wall Street Journal: "Opinion | Nvidia and Failing U.S. Export Controls" / NBC News: "Nvidia to restrict foreign chip buyers, as Anthropic CEO calls for export controls" (cos 0.692, borderline, label yes) LLM: different: Article A is an opinion piece about reports of Chinese access to high-end chips and calls for congressional investigation, while Article B reports on Nvidia's new restrictions on foreign chip buyers and the Anthropic CEO's call for export controls; they are related topics but distinct happenings.

### Broken by the LLM check (1)

- The New York Times: "Spain Swings Right, and Europe Wonders if a Wave Is Building" / NBC News: "Spain’s right triumphs, cheering Trump and sending shock waves across Europe" (cos 0.748, high, label yes)

### Articles split off by the guard, LLM check off (0)

- none

### Articles split off by the guard, LLM check on (6)

- The New York Times: Spain Swings Right, and Europe Wonders if a Wave Is Building (similarity 0.409 to BBC News: Who are Spain's People's Party and what do they stand for?)
- NBC News: Spain’s right triumphs, cheering Trump and sending shock waves across Europe (similarity 0.443 to The New York Times: Spain’s Far Right Weighs Joining Coalition, and Sánchez Quits as Socialist Chief)
- NewsNation: Jensen Huang will now testify in classified interview (similarity 0.147 to Wall Street Journal: Opinion | Nvidia and Failing U.S. Export Controls)
- The Hill: Congress must Ignore memes and ask tough questions of Jensen Huang (similarity 0.274 to NBC News: Nvidia to restrict foreign chip buyers, as Anthropic CEO calls for export controls)
- NewsNation: Huang faces split-screen moment in Washington with hearings, Nvidia conference (similarity 0.324 to NBC News: Nvidia to restrict foreign chip buyers, as Anthropic CEO calls for export controls)
- The New York Times: Jensen Huang in the Hot Seat (similarity 0.468 to The Hill: Nvidia tightens export control programs amid national security scandal)

### Cosine per labeled pair

| # | Outlet A | Outlet B | cos | band | label | off | on |
|---|---|---|---|---|---|---|---|
| 1 | The Hill | Washington Examiner | 0.898 | high | yes | yes | yes |
| 2 | Washington Times | NBC News | 0.860 | high | yes | yes | yes |
| 3 | NewsNation | The Hill | 0.845 | high | yes | yes | yes |
| 4 | HuffPost | Wall Street Journal | 0.822 | high | yes | yes | yes |
| 5 | HuffPost | NewsNation | 0.818 | high | yes | yes | yes |
| 6 | NewsNation | NBC News | 0.817 | high | yes | yes | yes |
| 7 | NewsNation | The Hill | 0.814 | high | yes | yes | yes |
| 8 | Washington Times | BBC News | 0.776 | high | yes | yes | yes |
| 9 | The Hill | Washington Times | 0.768 | high | yes | yes | yes |
| 10 | The New York Times | NBC News | 0.748 | high | yes | yes | no |
| 11 | The Guardian | The New York Times | 0.742 | high | yes | yes | yes |
| 12 | The New York Times | BBC News | 0.740 | high | yes | yes | yes |
| 13 | The Hill | Washington Examiner | 0.728 | high | yes | yes | yes |
| 14 | NewsNation | Fox News | 0.718 | high | yes | yes | yes |
| 15 | Wall Street Journal | NBC News | 0.692 | borderline | yes | no | yes |
| 16 | NBC News | New York Post | 0.687 | borderline | no | no | no |
| 17 | The Guardian | BBC News | 0.668 | borderline | yes | no | yes |
| 18 | The Guardian | NBC News | 0.640 | borderline | no | no | no |
| 19 | BBC News | Fox News | 0.628 | borderline | yes | no | yes |
| 20 | BBC News | The Hill | 0.608 | borderline | yes | no | no |
| 21 | The Hill | HuffPost | 0.583 | borderline | yes | no | yes |
| 22 | The Guardian | NBC News | 0.574 | borderline | no | no | no |
| 23 | The Guardian | New York Post | 0.536 | borderline | no | no | no |
| 24 | NBC News | Fox News | 0.527 | borderline | no | no | no |
| 25 | Washington Times | NewsNation | 0.512 | borderline | no | no | no |
| 26 | The New York Times | NewsNation | 0.506 | borderline | yes | no | no |
| 27 | Fox News | New York Post | 0.504 | borderline | no | no | no |
| 28 | New York Post | NBC News | 0.483 | low | no | no | no |
| 29 | The Guardian | New York Post | 0.432 | low | no | no | no |
| 30 | The Guardian | Fox News | 0.381 | low | no | no | no |
| 31 | Fox News | NBC News | 0.365 | low | no | no | no |
| 32 | The Hill | Washington Examiner | 0.358 | low | no | no | no |
| 33 | HuffPost | Wall Street Journal | 0.355 | low | no | no | no |
| 34 | HuffPost | NBC News | 0.285 | low | no | no | no |
| 35 | Washington Times | The Hill | 0.260 | low | no | no | no |
| 36 | Fox News | Vox | 0.242 | low | no | no | no |
| 37 | The Guardian | HuffPost | 0.241 | low | no | no | no |
| 38 | NewsNation | Washington Times | 0.236 | low | no | no | no |
| 39 | BBC News | The Guardian | 0.234 | low | no | no | no |
| 40 | The Hill | Wall Street Journal | 0.226 | low | no | no | no |
| 41 | New York Post | NewsNation | 0.196 | low | no | no | no |
| 42 | HuffPost | Washington Times | 0.181 | low | no | no | no |
| 43 | National Review | The New York Times | 0.179 | low | no | no | no |
| 44 | New York Post | The Guardian | 0.170 | low | no | no | no |
| 45 | NewsNation | The New York Times | 0.168 | low | no | no | no |
| 46 | Washington Times | The Hill | 0.161 | low | no | no | no |
| 47 | Washington Times | National Review | 0.156 | low | no | no | no |
| 48 | Fox News | HuffPost | 0.149 | low | no | no | no |
| 49 | NewsNation | HuffPost | 0.147 | low | no | no | no |
| 50 | Wall Street Journal | Washington Times | 0.145 | low | no | no | no |
| 51 | Fox News | The Guardian | 0.145 | low | no | no | no |
| 52 | Wall Street Journal | New York Post | 0.142 | low | no | no | no |
| 53 | BBC News | National Review | 0.134 | low | no | no | no |
| 54 | HuffPost | The Hill | 0.134 | low | no | no | no |
| 55 | BBC News | The New York Times | 0.132 | low | no | no | no |
| 56 | Fox News | New York Post | 0.119 | low | no | no | no |
| 57 | Washington Examiner | Fox News | 0.112 | low | no | no | no |
| 58 | The Guardian | Fox News | 0.111 | low | no | no | no |
| 59 | NBC News | HuffPost | 0.088 | low | no | no | no |
| 60 | Washington Times | National Review | 0.088 | low | no | no | no |
| 61 | The Hill | NBC News | 0.081 | low | no | no | no |
| 62 | Christian Science Monitor | Wall Street Journal | 0.077 | low | no | no | no |
| 63 | The Guardian | Wall Street Journal | 0.076 | low | no | no | no |
| 64 | The Hill | Christian Science Monitor | 0.067 | low | no | no | no |
| 65 | Fox News | NewsNation | 0.056 | low | no | no | no |
| 66 | The New York Times | New York Post | 0.055 | low | no | no | no |
| 67 | Fox News | NewsNation | 0.045 | low | no | no | no |
| 68 | The Guardian | NBC News | 0.045 | low | no | no | no |
| 69 | National Review | Washington Examiner | 0.040 | low | no | no | no |
| 70 | BBC News | The Hill | 0.038 | low | no | no | no |
| 71 | The Guardian | National Review | 0.028 | low | no | no | no |
| 72 | National Review | NBC News | 0.025 | low | no | no | no |
| 73 | NewsNation | BBC News | 0.018 | low | no | no | no |
| 74 | National Review | BBC News | 0.017 | low | no | no | no |
| 75 | NewsNation | The Hill | 0.013 | low | no | no | no |
| 76 | BBC News | The New York Times | 0.013 | low | no | no | no |
| 77 | BBC News | Vox | 0.012 | low | no | no | no |
| 78 | NewsNation | The New York Times | 0.007 | low | no | no | no |
| 79 | The Hill | Vox | 0.004 | low | no | no | no |
| 80 | National Review | New York Post | -0.001 | low | no | no | no |
| 81 | The Guardian | Vox | -0.007 | low | no | no | no |
| 82 | NBC News | Fox News | -0.012 | low | no | no | no |
| 83 | Fox News | Wall Street Journal | -0.021 | low | no | no | no |
| 84 | National Review | Washington Times | -0.023 | low | no | no | no |
| 85 | NewsNation | Wall Street Journal | -0.031 | low | no | no | no |
| 86 | Washington Times | HuffPost | -0.036 | low | no | no | no |
| 87 | The Guardian | NBC News | -0.042 | low | no | no | no |
| 88 | Vox | BBC News | -0.042 | low | no | no | no |
| 89 | National Review | New York Post | -0.045 | low | no | no | no |
| 90 | Fox News | NBC News | -0.052 | low | no | no | no |
| 91 | Washington Times | NBC News | -0.061 | low | no | no | no |
| 92 | Washington Times | NewsNation | -0.064 | low | no | no | no |
| 93 | Wall Street Journal | BBC News | -0.067 | low | no | no | no |
| 94 | Fox News | Wall Street Journal | -0.072 | low | no | no | no |
| 95 | The Hill | BBC News | -0.073 | low | no | no | no |
| 96 | Vox | BBC News | -0.085 | low | no | no | no |
| 97 | The Hill | NBC News | -0.102 | low | no | no | no |
| 98 | Vox | BBC News | -0.106 | low | no | no | no |
| 99 | The Guardian | Vox | -0.133 | low | no | no | no |
| 100 | New York Post | Wall Street Journal | -0.133 | low | no | no | no |

