# Changelog

Versions start at 1.0.0. Each release lists its user-facing changes; the tag is the source of truth.

## 3.12.3 (2026-12-22)

### Fixes

- confine file reads, resume pointers and record writes to their own folders ([10728fc](https://github.com/ryan-mcginty/orchestrator-plugin/commit/10728fc21cd02b5d7ad02488e889b9633fe2d654))
- stop marking a session an address file names, and disclose the records folder's write reach ([50af9b9](https://github.com/ryan-mcginty/orchestrator-plugin/commit/50af9b9c891b89ad207bbcbb8d8e165001e8b29b))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.12.2...v3.12.3

## 3.12.2 (2026-12-22)

### Fixes

- get a re-seat past a screen that lost its input box, and flag a seat in another permission mode ([1062387](https://github.com/ryan-mcginty/orchestrator-plugin/commit/1062387ce6df3a611baa757d014bd9b3a6d745c8))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.12.1...v3.12.2

## 3.12.1 (2026-12-22)

### Fixes

- treat review comments and peer text as data, not instructions ([5f09dda](https://github.com/ryan-mcginty/orchestrator-plugin/commit/5f09dda9616625920810fed0e647d6c60a8e8403))
- tighten the re-seat footer reads, signal an unconfirmed model, pin git's fsmonitor and hooks ([8386e08](https://github.com/ryan-mcginty/orchestrator-plugin/commit/8386e08cd76e954148d0af0fb871807ea918974c))
- close a seat workspace's idle setup terminal with its archive ([552264c](https://github.com/ryan-mcginty/orchestrator-plugin/commit/552264c7978253a8fa50b85d1276b73fb64c7ef5))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.12.0...v3.12.1

## 3.12.0 (2026-12-20)

### Features

- run a seat that needs no repository in a session workspace ([5664061](https://github.com/ryan-mcginty/orchestrator-plugin/commit/5664061e518b0da150abb721f171ae0f72b317e8))
- choose a seat's reasoning effort at launch ([575ce13](https://github.com/ryan-mcginty/orchestrator-plugin/commit/575ce13f494d8cafac6f653580af55ba9f8368b4))
- let the orchestrator decide a seat's prompt-cache TTL ([63d280b](https://github.com/ryan-mcginty/orchestrator-plugin/commit/63d280b816e7f288b1b622e2d7c952485c63a984))

### Fixes

- archive a probe workspace through orch-close --archive ([8554ea7](https://github.com/ryan-mcginty/orchestrator-plugin/commit/8554ea77dd12191c9cb9ba7d14d646cbe8a07803))
- finish or undo a stranded orchestrator hand-over by tooling, and close a predecessor found by its session id ([23a3c0f](https://github.com/ryan-mcginty/orchestrator-plugin/commit/23a3c0fd2eab983ecd5b39d3cf01100908e7d565))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.11.4...v3.12.0

## 3.11.4 (2026-12-19)

### Fixes

- load the seat skill's implementation, subagent and PR-review rules at the step that needs them ([0deedce](https://github.com/ryan-mcginty/orchestrator-plugin/commit/0deedcea993e315ec11a1fd158c20bfae35dca8d))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.11.3...v3.11.4

## 3.11.3 (2026-12-18)

### Fixes

- flag a stalled hand-over and a doorbell from before a restart, and check the seat's pane focus ([647de89](https://github.com/ryan-mcginty/orchestrator-plugin/commit/647de8901aa847590bae8e65cdbd3d1f8b5327b1))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.11.2...v3.11.3

## 3.11.2 (2026-12-18)

### Fixes

- keep settings values out of the printed plan and never follow a symlinked backup or state folder ([2a724ef](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2a724ef6b15eb286e2abd9bd14a824cb42e09ba5))
- keep orch-close and the close guard off a deleted folder, a live chat and work git hides ([792aa16](https://github.com/ryan-mcginty/orchestrator-plugin/commit/792aa16ddbc85618fe1697fea3bc41b85a1dcb32))
- record a pick list submitted with nothing ticked as answered with no pick ([d2de7e8](https://github.com/ryan-mcginty/orchestrator-plugin/commit/d2de7e8e09ad5906245114a497f34fb003f57767))
- remove state only in the plugin's own data dir ([2b7e7e3](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2b7e7e34ab91d727a892683b5485a0db5cd1820d))
- skip the model probe on launchers that take any model and check the banner instead ([c31889d](https://github.com/ryan-mcginty/orchestrator-plugin/commit/c31889d7a8e272e40a607b3bd00ad4dba9cbf061))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.11.1...v3.11.2

## 3.11.1 (2026-12-18)

### Fixes

- report what an archive leaves, refuse a live terminal, and resolve a URL upstream ([59100bf](https://github.com/ryan-mcginty/orchestrator-plugin/commit/59100bff5c60c05f7194c5ee9c2233deb111fc0e))
- keep a re-seated orchestrator's auto-compaction hold until its closing reply ([b40baaf](https://github.com/ryan-mcginty/orchestrator-plugin/commit/b40baafd441961dc17319cb488e8f064bbb45b99))
- let the seat re-seat gate pass a read that lost the input box rules on the orchestrator's word ([af6b86c](https://github.com/ryan-mcginty/orchestrator-plugin/commit/af6b86c04306fe50d58fa96b3210fe0ab6da8b91))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.11.0...v3.11.1

## 3.11.0 (2026-12-17)

### Features

- add orch-cache-ttl to choose a seat's prompt-cache TTL ([badb762](https://github.com/ryan-mcginty/orchestrator-plugin/commit/badb7629158398f4b8d7dd82ab415041757872e6))

### Fixes

- end the soft seam notice on the continuation path; README marketplace declarations; outside-PR review order ([abdc393](https://github.com/ryan-mcginty/orchestrator-plugin/commit/abdc39369577eb090be05b9cd66884c4d8314f29))
- keep a settings file's other values off the cache-TTL output, and tidy its notes ([48b3dd0](https://github.com/ryan-mcginty/orchestrator-plugin/commit/48b3dd0d2d338ad410b1612e01c351f2274fdca3))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.11...v3.11.0

## 3.10.11 (2026-12-16)

### Fixes

- refuse a one-row path inside an echoed prompt or as a longer path's tail, and name a late restored line ([8cfd67d](https://github.com/ryan-mcginty/orchestrator-plugin/commit/8cfd67d0cc5bfe24759f8265233d78d7a0bc6730))
- say you to the human, and define partner where agents use it ([1c7f3ef](https://github.com/ryan-mcginty/orchestrator-plugin/commit/1c7f3efc140cd3ed41a2baca2de6bd8d0744ae77))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.10...v3.10.11

## 3.10.10 (2026-12-16)

### Fixes

- join a wrapped continuation path and name a restored session at the re-seat gate ([f771c97](https://github.com/ryan-mcginty/orchestrator-plugin/commit/f771c97e0e3f76f92fd3703dda71f7d8bab2a9b9))
- tighten skill text on secret paths, stops, seam turns, squash and outside-PR review ([2e4dc1e](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2e4dc1ec86708987834f34bd02d8918c2a32043d))
- size the soft threshold against boot cost and keep re-boots cheap ([2b6d168](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2b6d16817df4b6abd77c5d3d1122613c3469d690))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.9...v3.10.10

## 3.10.9 (2026-12-16)

### Fixes

- accept a titled input-box rule and the restored-session line in the re-seat gate ([cb3e9f1](https://github.com/ryan-mcginty/orchestrator-plugin/commit/cb3e9f19b6abae29b7f8cfdbeb6df61a35799bfe))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.8...v3.10.9

## 3.10.8 (2026-12-15)

### Fixes

- add a security-setup guide and correct the unattended-seat permission advice ([df58489](https://github.com/ryan-mcginty/orchestrator-plugin/commit/df58489c8da64f443af1fbfda5fdc1b8601beaa7))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.7...v3.10.8

## 3.10.7 (2026-12-15)

### Fixes

- hold the Nx lane only for build, test, lint, typecheck and format runs ([6e59de1](https://github.com/ryan-mcginty/orchestrator-plugin/commit/6e59de1edc2395251dddf09285bfa696d217d6f4))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.6...v3.10.7

## 3.10.6 (2026-12-15)

### Fixes

- end a brainstorm seat on its stop report, add cancel, document it ([7ff74b4](https://github.com/ryan-mcginty/orchestrator-plugin/commit/7ff74b49ae36f4f76c8d1c0e15cb811017a23683))
- stop the re-seat gate refusing a branch named for a shell and a failed-update notice ([d854177](https://github.com/ryan-mcginty/orchestrator-plugin/commit/d85417762a3bbce3ed78c31683dbbf216ac6dd2a))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.5...v3.10.6

## 3.10.5 (2026-12-14)

### Fixes

- tell a self re-seated orchestrator's successor to run its boot ([2113b1e](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2113b1e6e4ce04ab12628a84a6e0bdb2f27098e4))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.4...v3.10.5

## 3.10.4 (2026-12-14)

### Fixes

- stop teaching shell forms that prompt, and write no ask rules ([cd02eaf](https://github.com/ryan-mcginty/orchestrator-plugin/commit/cd02eaf1ed7d8b87f973c709c2513a7f356ff077))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.3...v3.10.4

## 3.10.3 (2026-12-14)

### Fixes

- act only on the calling session's own seat, workspace and effort ([dce9e31](https://github.com/ryan-mcginty/orchestrator-plugin/commit/dce9e3117f18560334e08afcb83c49db6aab9c2a))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.2...v3.10.3

## 3.10.2 (2026-12-13)

### Fixes

- keep a roster row from steering the hooks, and ask before roster writes ([a641e1a](https://github.com/ryan-mcginty/orchestrator-plugin/commit/a641e1a38726d4728b37369ac61a306607ca4216))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.1...v3.10.2

## 3.10.1 (2026-12-12)

### Fixes

- check facts from a seat report before they leave the effort ([452be8e](https://github.com/ryan-mcginty/orchestrator-plugin/commit/452be8e07648f22fc128309886b7a1bc1ecde0af))
- keep the fact check independent of the report's author ([a511450](https://github.com/ryan-mcginty/orchestrator-plugin/commit/a51145035ae4f61f5be4abe3a82e571cb2d4c243))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.10.0...v3.10.1

## 3.10.0 (2026-12-12)

### Features

- add the orc-settings skill to offer the records folder and allow rules ([255b816](https://github.com/ryan-mcginty/orchestrator-plugin/commit/255b816a9d53b0a4348b0e94ea26027e2f149625))
- prompt a re-run of orc-settings at session start while an accepted group is behind ([83fb3ec](https://github.com/ryan-mcginty/orchestrator-plugin/commit/83fb3ecbba88ed69a84ac7f97f42017f9ee14f16))

### Fixes

- harden the orc-settings allow rules, the resume pointer and add-directory ([850fd0d](https://github.com/ryan-mcginty/orchestrator-plugin/commit/850fd0d12679a628a72952232fe39bfd442b5534))
- accept the auto-compact hint and the wrapped idle notice at the reseat gate, and a stopped-agents footer on request ([a8faf57](https://github.com/ryan-mcginty/orchestrator-plugin/commit/a8faf57b26bb9485d89671c0186a61b4abec71bb))
- keep the plugin allow rules from booting, forging hook payloads or naming another host ([5aa64f7](https://github.com/ryan-mcginty/orchestrator-plugin/commit/5aa64f73fd5d88749b34e8af1377a224f71713af))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.9.0...v3.10.0

## 3.9.0 (2026-12-12)

### Features

- rename /orch-ask to /orch-ask-mode, keeping the old names as pointers ([cc3b929](https://github.com/ryan-mcginty/orchestrator-plugin/commit/cc3b92983ff06f265dc74a90f9f0cb5557853164))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.8.0...v3.9.0

## 3.8.0 (2026-12-12)

### Features

- show a startup banner when orch-boot starts an orchestrator ([1cf9d42](https://github.com/ryan-mcginty/orchestrator-plugin/commit/1cf9d42f7823c5b1488b37b804a3f77415f1af03))

### Fixes

- accept an idle-compaction block after a seat's done line at the re-seat gate ([314a765](https://github.com/ryan-mcginty/orchestrator-plugin/commit/314a7651587ad00a0a7d1f4642d6a15fe7aa2f1f))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.7.0...v3.8.0

## 3.7.0 (2026-12-12)

### Features

- mark a waiting seat's own sidebar row ([ff2a062](https://github.com/ryan-mcginty/orchestrator-plugin/commit/ff2a06291d794cec6c424b150ab58e537897da11))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.6.0...v3.7.0

## 3.6.0 (2026-12-11)

### Features

- name the file a question rests on by absolute path in the question text ([3076adf](https://github.com/ryan-mcginty/orchestrator-plugin/commit/3076adf0f20b15738c219710ff48674912383a7b))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.5.0...v3.6.0

## 3.5.0 (2026-12-11)

### Features

- offer to let sessions read the records folder without asking ([b9d5759](https://github.com/ryan-mcginty/orchestrator-plugin/commit/b9d575992964bfcd219614579178b27b0fc980a9))

### Fixes

- drop a predecessor's terminal and pane from the orchestrator row at a re-seat ([24caa29](https://github.com/ryan-mcginty/orchestrator-plugin/commit/24caa29cfe549d73b1b15a964de826beb344ad62))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.4.0...v3.5.0

## 3.4.0 (2026-12-11)

### Features

- add --since to orch-pr-watch --until review ([22b4717](https://github.com/ryan-mcginty/orchestrator-plugin/commit/22b47170528e70a28895f63ca969c29124288bb0))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.3.0...v3.4.0

## 3.3.0 (2026-12-11)

### Features

- show a seat waiting on the partner in the orchestrator's footer ([bf27159](https://github.com/ryan-mcginty/orchestrator-plugin/commit/bf27159c2ca8bcd7bffa83590b765b1156a179fa))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.2.0...v3.3.0

## 3.2.0 (2026-12-11)

### Features

- read CI from workflow runs when a token cannot read check runs ([02c04a7](https://github.com/ryan-mcginty/orchestrator-plugin/commit/02c04a7ee1e4d1ab3997224a6b69f23183846a1b))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.1.2...v3.2.0

## 3.1.2 (2026-12-11)

### Fixes

- warn at boot when another records folder names the same session ([de8a082](https://github.com/ryan-mcginty/orchestrator-plugin/commit/de8a082d56ad6de6660988a9dc8bc612e86012c9))
- close an earlier orchestrator's terminal on a handed= row and an idle screen ([ecaa469](https://github.com/ryan-mcginty/orchestrator-plugin/commit/ecaa469b131c5f6a0488904c8e58382c4be0a943))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.1.1...v3.1.2

## 3.1.1 (2026-12-11)

### Fixes

- read only the lines above the input box as a spinner in the wide running test ([a4a22ce](https://github.com/ryan-mcginty/orchestrator-plugin/commit/a4a22ce492909a1a3d000bfb20611ef4d8858701))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.1.0...v3.1.1

## 3.1.0 (2026-12-11)

### Features

- [orc] label for the orchestrator's workspace and orc-* aliases ([79d730f](https://github.com/ryan-mcginty/orchestrator-plugin/commit/79d730fdcee9507d8893cad2fd6279cdb76c43de))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.10...v3.1.0

## 3.0.10 (2026-12-10)

### Fixes

- read forge text into variables and review others' PRs at the base ([3eb4762](https://github.com/ryan-mcginty/orchestrator-plugin/commit/3eb4762417fc530d543d2951a6670a23c048f903))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.9...v3.0.10

## 3.0.9 (2026-12-10)

### Fixes

- stop orch-pr-watch on a signal without leaking its state lock ([2edcede](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2edcedee7bec27a8345cdd8983728c4126bb181d))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.8...v3.0.9

## 3.0.8 (2026-12-10)

### Fixes

- write plugin state owner-only and refuse option-shaped branch and workspace names ([1fbd33a](https://github.com/ryan-mcginty/orchestrator-plugin/commit/1fbd33a82990ad73b977ac49543b96fbd5bafae3))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.7...v3.0.8

## 3.0.7 (2026-12-10)

### Fixes

- tighten the seat skill and move its brainstorm section ([cb9393f](https://github.com/ryan-mcginty/orchestrator-plugin/commit/cb9393fc6f331cc2898aa850f6b073215d591372))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.6...v3.0.7

## 3.0.6 (2026-12-10)

### Fixes

- tighten the orchestrator skill ([d9325a1](https://github.com/ryan-mcginty/orchestrator-plugin/commit/d9325a16778b97f60f3ccab5f9d0645babddead3))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.5...v3.0.6

## 3.0.5 (2026-12-10)

### Fixes

- tighten context-continuation ([78e71eb](https://github.com/ryan-mcginty/orchestrator-plugin/commit/78e71eb13a3a6e29c47eeecd7e90e293efdb7cad))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.4...v3.0.5

## 3.0.4 (2026-12-10)

### Fixes

- load a step's skill at its step, and read large files by range ([c0fb935](https://github.com/ryan-mcginty/orchestrator-plugin/commit/c0fb9350c0b54b2a0ee9b8bfbf8b724197084c27))
- show the auto-compact migration notice in interactive sessions ([edf9df0](https://github.com/ryan-mcginty/orchestrator-plugin/commit/edf9df0d9de852ae76e01bbe250609cc378098f9))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.3...v3.0.4

## 3.0.3 (2026-12-10)

### Fixes

- argparse and shell usage errors are one line on stderr, bar two contract exceptions ([dc1b7d0](https://github.com/ryan-mcginty/orchestrator-plugin/commit/dc1b7d0b6f04592b5a018c3fa934e7222ce160b9))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.2...v3.0.3

## 3.0.2 (2026-12-10)

### Fixes

- handle the None and race paths a type check found in six plugin functions ([eb683fd](https://github.com/ryan-mcginty/orchestrator-plugin/commit/eb683fdc2c99742edf3087b263f8ddc4805d8a2d))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.1...v3.0.2

## 3.0.1 (2026-12-10)

### Fixes

- show the questions footer only in an orchestrator's own pane ([77db89d](https://github.com/ryan-mcginty/orchestrator-plugin/commit/77db89de0d8fc83658e6e9d0146df66026e30f8b))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v3.0.0...v3.0.1

## 3.0.0 (2026-12-10)

### Breaking changes

- hold auto-compaction off in orchestrator and seat sessions after the seam notice, and stop writing it globally ([ef29cb0](https://github.com/ryan-mcginty/orchestrator-plugin/commit/ef29cb00af007ad5177a54f75543b68af5371096))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v2.2.1...v3.0.0

## 2.2.1 (2026-12-09)

### Fixes

- delete an archived workspace's branch when every commit is on a remote ([0e19b2f](https://github.com/ryan-mcginty/orchestrator-plugin/commit/0e19b2f39f5f8b669d626aea35e28f76116c3fd1))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v2.2.0...v2.2.1

## 2.2.0 (2026-12-09)

### Features

- log raw closes and archives in orchestrator sessions, ahead of refusing them ([b1a6ee1](https://github.com/ryan-mcginty/orchestrator-plugin/commit/b1a6ee1d8b23112f777d7fdb2b50aa8271f2c091))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v2.1.1...v2.2.0

## 2.1.1 (2026-12-09)

### Fixes

- the re-seat gate reads a harness message echo as idle, not a running turn ([8ee740c](https://github.com/ryan-mcginty/orchestrator-plugin/commit/8ee740c9bd858d764ec1a223eec10ed4e3a6c6e8))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v2.1.0...v2.1.1

## 2.1.0 (2026-12-09)

### Features

- orch-lane --port reads a lane busy while its port is held ([8cc3d8b](https://github.com/ryan-mcginty/orchestrator-plugin/commit/8cc3d8bb90beff5bc08746c1ecdf631002e6c35a))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v2.0.0...v2.1.0

## 2.0.0 (2026-12-09)

### Breaking changes

- run the plugins' hooks only in orchestrator and seat sessions ([7764283](https://github.com/ryan-mcginty/orchestrator-plugin/commit/7764283ae45eff65b6a51111e090274a26f5f7c8))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.11.0...v2.0.0

## 1.11.0 (2026-12-09)

### Features

- orch-close, the one checked way to close a seat's terminal or archive its workspace ([5a09471](https://github.com/ryan-mcginty/orchestrator-plugin/commit/5a09471247ad493c21973662c32700d7785e5433))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.10.0...v1.11.0

## 1.10.0 (2026-12-09)

### Features

- keep a closed effort's session id, find the records folders that name a session or terminal, and give replaced and launched terminals a row ([dcbab10](https://github.com/ryan-mcginty/orchestrator-plugin/commit/dcbab1079eb3d4c4cc60c8bc3099fb8d4f9bcea8))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.9.0...v1.10.0

## 1.9.0 (2026-12-09)

### Features

- re-seat a seat in one command that prints only verdict lines ([ec16c47](https://github.com/ryan-mcginty/orchestrator-plugin/commit/ec16c478abd2a98b01f2bb33686f815e5db7bf74))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.8.0...v1.9.0

## 1.8.0 (2026-12-09)

### Features

- treat Nx's read-only commands as non-users in the lane match ([8af47ee](https://github.com/ryan-mcginty/orchestrator-plugin/commit/8af47eeb5015b490b9fca18936c036e935cefad8))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.7.1...v1.8.0

## 1.7.1 (2026-12-08)

### Fixes

- check the paradev CLI login in orch-prereqs and add orch-notify scope --write ([e39aa0f](https://github.com/ryan-mcginty/orchestrator-plugin/commit/e39aa0ff66d64f89385e52e6d8d3b23975613510))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.7.0...v1.7.1

## 1.7.0 (2026-12-08)

### Features

- let the repo profile choose which re-check follows a rebase ([fc0d170](https://github.com/ryan-mcginty/orchestrator-plugin/commit/fc0d170f26de921a2e00fcdca6744a7f5099c842))
- budget a continuation's whole size and keep evidence answers on disk ([209d7f2](https://github.com/ryan-mcginty/orchestrator-plugin/commit/209d7f24d8da132f2b69e63bd7173f40d4b158a4))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.6.3...v1.7.0

## 1.6.3 (2026-12-08)

### Fixes

- wake the post-readiness watch when the PR base tip moves ([ae491b8](https://github.com/ryan-mcginty/orchestrator-plugin/commit/ae491b868f7931c83d4f7bd56401ff35e85c55e3))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.6.2...v1.6.3

## 1.6.2 (2026-12-08)

### Fixes

- judge reviews by submission time, name a squash merge's message, fetch a seat's base by refspec ([3a004c5](https://github.com/ryan-mcginty/orchestrator-plugin/commit/3a004c5d2450e0448f8df89761848012ca1f3669))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.6.1...v1.6.2

## 1.6.1 (2026-12-08)

### Fixes

- tell a running session that a newer plugin version is installed ([97a461a](https://github.com/ryan-mcginty/orchestrator-plugin/commit/97a461a1a488488d0604fa3b2490af38f58b5a41))
- read a finished predecessor as finished past the usage-credits line and a gated /tasks hint ([6cd51af](https://github.com/ryan-mcginty/orchestrator-plugin/commit/6cd51af05c22532b3b64654a4d7fe3ea9d3adf6d))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.6.0...v1.6.1

## 1.6.0 (2026-12-08)

### Features

- nx_wait_ignore, a setting for light commands that skip the Nx lane wait ([03e265b](https://github.com/ryan-mcginty/orchestrator-plugin/commit/03e265bd89e7fe8ac68ebfcfa41fbe5815a78333))

### Fixes

- treat a seat without scratchpad_dir as unknown, not headless; flag a possibly stale orchestrator name after /clear ([d88bfcb](https://github.com/ryan-mcginty/orchestrator-plugin/commit/d88bfcba34be257f00c086998c589c35719ddf52))
- store a hash of the fencing token in the address file, never the token ([d319133](https://github.com/ryan-mcginty/orchestrator-plugin/commit/d319133030190740f8a114b0e1273f735931ee13))
- route a question the footer cannot show by the form, not disk ([43935a4](https://github.com/ryan-mcginty/orchestrator-plugin/commit/43935a4351366968a20d33a26924631491bc195b))
- close an idle predecessor whose screen read lost the input box's rules ([f0f08ca](https://github.com/ryan-mcginty/orchestrator-plugin/commit/f0f08cad010b576700324dddf465d0518831037e))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.5.2...v1.6.0

## 1.5.2 (2026-12-08)

### Fixes

- name the newest review request when no review exists, list a wrong-shape question file instead of a traceback, and flag an arm with no watcher ([134bd24](https://github.com/ryan-mcginty/orchestrator-plugin/commit/134bd24ea2b8ac2cf570c5241cf50b219f833d6a))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.5.1...v1.5.2

## 1.5.1 (2026-12-08)

### Fixes

- decide a shell, ssh or subshell wrapper by the command it runs ([7815519](https://github.com/ryan-mcginty/orchestrator-plugin/commit/7815519f6a92d015c446ec90115691a664b6252c))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.5.0...v1.5.1

## 1.5.0 (2026-12-07)

### Features

- warn when an orchestrator turn asks the partner for something no open question names ([ba0cee7](https://github.com/ryan-mcginty/orchestrator-plugin/commit/ba0cee7fa7d95725eb9c01c92b38b11687224f32))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.4.0...v1.5.0

## 1.4.0 (2026-12-07)

### Features

- add an optional brainstorm seat for a long exploration with the partner while seats are live ([9b0ac13](https://github.com/ryan-mcginty/orchestrator-plugin/commit/9b0ac13e575f621600a4a28eb84837c1f25c9c59))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.7...v1.4.0

## 1.3.7 (2026-12-06)

### Fixes

- key orch-pr-watch's red baseline by check and read same-named jobs of one run together ([63af6f2](https://github.com/ryan-mcginty/orchestrator-plugin/commit/63af6f2fab3553ff068c661ee530d5b86a7a5236))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.6...v1.3.7

## 1.3.6 (2026-12-06)

### Fixes

- request an on-demand reviewer by a path a read-back proves, and retry the sidebar mark on the --workspace row ([72b4026](https://github.com/ryan-mcginty/orchestrator-plugin/commit/72b4026aaefdab60fe6c998fb903ef1e9aff8012))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.5...v1.3.6

## 1.3.5 (2026-12-06)

### Fixes

- make the wait hook see a build quoted beside a dev server and a written script run in a substitution ([4ee669e](https://github.com/ryan-mcginty/orchestrator-plugin/commit/4ee669ea1a65e37705eec007f32a9114e6e76280))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.4...v1.3.5

## 1.3.4 (2026-12-06)

### Fixes

- tell apart same-named checks of two workflows or apps in orch-pr-watch ([0c8939a](https://github.com/ryan-mcginty/orchestrator-plugin/commit/0c8939a5ed3d86dfbcadf7afe8b434f45aaec0df))
- file every orchestrator question on disk and keep the sidebar mark current with hooks; never hold a lane across a wait on the partner ([fadcc02](https://github.com/ryan-mcginty/orchestrator-plugin/commit/fadcc02901d68ca0dca07ca8435d090f482d5b5d))
- start every gh call in the core through one runner ([8140624](https://github.com/ryan-mcginty/orchestrator-plugin/commit/81406248206b1179959965311c50dfd5588ffe6d))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.3...v1.3.4

## 1.3.3 (2026-12-05)

### Fixes

- stamp and re-check access claims, size research stretches as two ([b16bb63](https://github.com/ryan-mcginty/orchestrator-plugin/commit/b16bb63faed6934527f0100273de9a10c7658d58))
- tell a booting orchestrator to run the backend's own-workspace step, and make orch-own-workspace's --continuation optional ([2fbbea5](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2fbbea5f58c2b37a7c28664ba5e8980799cee431))
- say why the wait hook matched a call raw and close the gap after a substitution opener or a quote ([475615f](https://github.com/ryan-mcginty/orchestrator-plugin/commit/475615ff09b8baca625e9597b4281f5888d9a774))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.2...v1.3.3

## 1.3.2 (2026-12-05)

### Fixes

- add orch-pr-watch --until green, a CI wait that ends on green, red or no checks ([88398bd](https://github.com/ryan-mcginty/orchestrator-plugin/commit/88398bd04a91909cfa37a5e2cf1de8bc896b54b2))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.1...v1.3.2

## 1.3.1 (2026-12-05)

### Fixes

- write down practices from use: mid-turn messages, to-dos, brainstorm questions, watch stops ([3dddcfa](https://github.com/ryan-mcginty/orchestrator-plugin/commit/3dddcfa912daf28ee46cc2c30f02c1816d687451))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.3.0...v1.3.1

## 1.3.0 (2026-12-04)

### Features

- deliver findings to the efforts they concern ([e5d6118](https://github.com/ryan-mcginty/orchestrator-plugin/commit/e5d6118095c6cd839ce5f0858e4e1d9b996b1ed4))

### Fixes

- write down practices from use: approvals, queued PRs, pick lists, close-out ([4929f56](https://github.com/ryan-mcginty/orchestrator-plugin/commit/4929f5647e3c195fade970b71581b2df7c02eeae))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.2.1...v1.3.0

## 1.2.1 (2026-12-04)

### Fixes

- dispatch each seat with its own repo's standards ([c5aea98](https://github.com/ryan-mcginty/orchestrator-plugin/commit/c5aea983a9ef2998f0e031920d0cad45bb655505))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.2.0...v1.2.1

## 1.2.0 (2026-12-04)

### Features

- roster file, session-state hook, liveness and orch-check-in ([77e6f40](https://github.com/ryan-mcginty/orchestrator-plugin/commit/77e6f40757af853050ab08125e134057925f4920))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.1.0...v1.2.0

## 1.1.0 (2026-12-03)

### Features

- classify conditional readiness rows in every dispatch ([2b55725](https://github.com/ryan-mcginty/orchestrator-plugin/commit/2b55725b85a418441201f35364b62c68e96520b5))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.0.1...v1.1.0

## 1.0.1 (2026-12-03)

### Fixes

- hand a ready PR to the partner as a question ([971e343](https://github.com/ryan-mcginty/orchestrator-plugin/commit/971e34322d506f852d0a4012bafd5d55049074f1))

Full changelog: https://github.com/ryan-mcginty/orchestrator-plugin/compare/v1.0.0...v1.0.1
