# Changelog

## [0.23.3](https://github.com/uniskela/adhd-hub/compare/v0.23.2...v0.23.3) (2026-12-27)


### Bug Fixes

* **capture:** avoid splitting surrogate pairs at the share limit ([#396](https://github.com/uniskela/adhd-hub/issues/396)) ([abe9e86](https://github.com/uniskela/adhd-hub/commit/abe9e8664f4a1943c18140d38238a5a0411b7202))
* **capture:** do not split surrogate pairs when clipping the thought title ([#398](https://github.com/uniskela/adhd-hub/issues/398)) ([72fd225](https://github.com/uniskela/adhd-hub/commit/72fd225cb86e791e1a4872677437c6b42fdbcb50))
* **deps:** bump the github-actions group with 2 updates ([#400](https://github.com/uniskela/adhd-hub/issues/400)) ([5495d26](https://github.com/uniskela/adhd-hub/commit/5495d262d3ccc0a4fbf956f02c4dbf8173086f72))
* **deps:** bump the python-dependencies group with 3 updates ([#405](https://github.com/uniskela/adhd-hub/issues/405)) ([a2e643b](https://github.com/uniskela/adhd-hub/commit/a2e643b628daf9f49ce37479cd2565b88271dacb))
* **deps:** bump the python-dependencies group with 4 updates ([#399](https://github.com/uniskela/adhd-hub/issues/399)) ([9dd97a5](https://github.com/uniskela/adhd-hub/commit/9dd97a5ac79ba880ef6cf9053f891568f78e87bd))
* **reminders:** keep due reminders visible when returning to Now ([#397](https://github.com/uniskela/adhd-hub/issues/397)) ([d801ef9](https://github.com/uniskela/adhd-hub/commit/d801ef93ca1c3ce07bc23e9e404bdbee8fbc03f3))


### Documentation

* bump version stamps to v0.23.2 ([#395](https://github.com/uniskela/adhd-hub/issues/395)) ([ce8ce9a](https://github.com/uniskela/adhd-hub/commit/ce8ce9aef2f7da3b0cbbd0f9fdc4746a50a3d30c))

## [0.23.2](https://github.com/uniskela/adhd-hub/compare/v0.23.1...v0.23.2) (2026-12-14)


### Bug Fixes

* **deps:** bump googleapis/release-please-action ([#391](https://github.com/uniskela/adhd-hub/issues/391)) ([f086059](https://github.com/uniskela/adhd-hub/commit/f086059316ae91d744b9167ab7132e2d9f107efa))
* **deps:** bump the python-dependencies group with 3 updates ([#390](https://github.com/uniskela/adhd-hub/issues/390)) ([7bddf85](https://github.com/uniskela/adhd-hub/commit/7bddf858753023c9c83082d6a8b4065fffd7544b))

## [0.23.1](https://github.com/uniskela/adhd-hub/compare/v0.23.0...v0.23.1) (2026-12-09)


### Bug Fixes

* **deps:** bump astral-sh/setup-uv ([#385](https://github.com/uniskela/adhd-hub/issues/385)) ([2bf5af4](https://github.com/uniskela/adhd-hub/commit/2bf5af4824af3e663295cb244f8060b4629bfd51))
* **deps:** bump the python-dependencies group across 1 directory with 4 updates ([#384](https://github.com/uniskela/adhd-hub/issues/384)) ([1d19f5c](https://github.com/uniskela/adhd-hub/commit/1d19f5c4f7a27f88eea3c70ba2c39245f5cd8adf))
* **ui:** add project picker to Backlog screen ([#388](https://github.com/uniskela/adhd-hub/issues/388)) ([36a05a2](https://github.com/uniskela/adhd-hub/commit/36a05a288ea8b64bb80455f02a67aa0b4266b8ca))
* **ui:** drop Backlog async results after a project switch ([#389](https://github.com/uniskela/adhd-hub/issues/389)) ([7c327d1](https://github.com/uniskela/adhd-hub/commit/7c327d19803b0133ba5b551734bc8d7b94b7f135))


### Documentation

* catch up v0.23.0 stamps and Forge Backlog links ([#386](https://github.com/uniskela/adhd-hub/issues/386)) ([4a1895f](https://github.com/uniskela/adhd-hub/commit/4a1895f001f9fa0e1f5a4b58df89ffe88ec75c49))

## [0.23.0](https://github.com/uniskela/adhd-hub/compare/v0.22.1...v0.23.0) (2026-12-05)


### Features

**Forge Backlog Manager** discovers and classifies forge issues, groups related work, and lets you review consolidation and local migration in a responsive mobile dashboard. Hub preserves original issue snapshots and comments and records approved changes in a durable audit journal. Scans support cooperative cancellation.

* **Opt-in rollout.** Backlog Manager is disabled by default after installation and upgrades.
* **GitHub scope.** Remote closure supports Backlog, Todo, and In progress. Closing sets Not planned. Reopening always sets Backlog. The Hub snapshot retains the original status, which requires a separate GitHub edit to restore. Null, absent, and other unsupported statuses are excluded from remote writes. Eligible local-only migration remains available.
* **Approvals and backups.** Remote changes require project opt-in and separate interactive approval with the operator key. Hub verifies local persistence before remote closure. Projects with the backup gate enabled require fresh encrypted CLI backup evidence.
* **Recovery.** Recovery execution is CLI-only. Unresolved or conflicting outcomes remain protected. Retrying an unresolved delivery permanently restricts that approval to readback, and further writes require separate approval.
* **Gitea scope.** Detail reads and recovery were verified on Gitea 1.22.6 within the documented pagination and request limits. Incomplete comment or timeline history remains protected.

[Forge Backlog Manager migration guide](https://uniskela.github.io/adhd-hub/forge-backlog-migration/) · [Integration PR #380](https://github.com/uniskela/adhd-hub/pull/380)


### Bug Fixes

* **deps:** bump the python-dependencies group across 1 directory with 7 updates ([#367](https://github.com/uniskela/adhd-hub/issues/367)) ([206ad36](https://github.com/uniskela/adhd-hub/commit/206ad360310b3c768aa784f102d9ad8b580787b5))
* **deps:** bump the python-dependencies group with 3 updates ([#378](https://github.com/uniskela/adhd-hub/issues/378)) ([0ec41c8](https://github.com/uniskela/adhd-hub/commit/0ec41c808526dc506a8ccd46e7558c19ebc86d06))
* **forge:** cancel backlog classification and reuse overlap inputs ([3bee689](https://github.com/uniskela/adhd-hub/commit/3bee689aab2f39a0b9eefd1f33f9a32baaed8406))
* **forge:** gate GitHub statusless writes and disclose reopen status ([a1ab560](https://github.com/uniskela/adhd-hub/commit/a1ab560cd8f7cbb679abe74ff47f16c232801eb0))
* **forge:** guard GitHub issue status and preserve readback audit attempts ([5d697ab](https://github.com/uniskela/adhd-hub/commit/5d697ab20e379d4bc66da4b3abfe994c012d94e7))
* **forge:** handle summary-only operation status in CLI ([e35712e](https://github.com/uniskela/adhd-hub/commit/e35712e376d2da61da3c74db4c601f1d9c4375f2))
* **forge:** reconcile GitHub backlog writes from provider evidence ([ff88b22](https://github.com/uniskela/adhd-hub/commit/ff88b228113fc8f4642ace6b3c4082ac648c30f0))
* **ui:** bind Backlog approvals to reviewed manifests ([530cc9b](https://github.com/uniskela/adhd-hub/commit/530cc9bc54f78905ebb01ee21db4ba3afaca7e97))
* **ui:** harden Backlog mobile PWA cache and approval safety ([dcd6135](https://github.com/uniskela/adhd-hub/commit/dcd6135ae8e38b9d9e4307298c9751c9c5aee2da))
* **ui:** refine Forge Backlog mobile layout ([a675608](https://github.com/uniskela/adhd-hub/commit/a675608e2e86566d55adae8ed214db824b80db6e))
* **ui:** resolve approval validation CI findings ([91ad31d](https://github.com/uniskela/adhd-hub/commit/91ad31d26f00f75e14284031b851ce33ccedf26d))
* **ui:** validate complete Forge Backlog approval manifests ([bc747f9](https://github.com/uniskela/adhd-hub/commit/bc747f9c5c5f5929f847c36f62519013443bd9d9))


### Documentation

* **forge:** reconcile backlog architecture and owner decisions ([5351344](https://github.com/uniskela/adhd-hub/commit/53513444c1a84fbb5b0397005fc72fd5a73c9808))
* **forge:** record mobile integration and recovery boundary ([82fcb66](https://github.com/uniskela/adhd-hub/commit/82fcb664ae0ef58b36a16a88fd73e0212ccb0089))
* note setup/sync-project --allow-downgrade ([#365](https://github.com/uniskela/adhd-hub/issues/365)) ([36ccc24](https://github.com/uniskela/adhd-hub/commit/36ccc2428b3c40ba68410df78b6a55082ca4a1a1))

## [0.22.1](https://github.com/uniskela/adhd-hub/compare/v0.22.0...v0.22.1) (2026-11-08)


### Bug Fixes

* **sync:** refuse guidance downgrades from outdated CLI ([#361](https://github.com/uniskela/adhd-hub/issues/361)) ([61741cd](https://github.com/uniskela/adhd-hub/commit/61741cd388cba53f5e7a964e55cf8b02fb8474cc))

## [0.22.0](https://github.com/uniskela/adhd-hub/compare/v0.21.1...v0.22.0) (2026-11-03)


### Features

* **progress:** add accessible completion calendar and visual activity summary ([#349](https://github.com/uniskela/adhd-hub/issues/349)) ([c42c164](https://github.com/uniskela/adhd-hub/commit/c42c16476af65f5f35784bb02191a144fec7103e))
* **progress:** add ledger-backed activity insights (Slice A) ([#345](https://github.com/uniskela/adhd-hub/issues/345)) ([27809fe](https://github.com/uniskela/adhd-hub/commit/27809fe0e3c12025fc596c69c63f079ab5f0edc0))
* **progress:** paginate completion calendar table by month ([#352](https://github.com/uniskela/adhd-hub/issues/352)) ([a19ab6d](https://github.com/uniskela/adhd-hub/commit/a19ab6df0263e762573a52becfbc84085295e9a9))
* **search:** add local-first global search for Wave 8 ([#338](https://github.com/uniskela/adhd-hub/issues/338)) ([d9953c2](https://github.com/uniskela/adhd-hub/commit/d9953c29fd56c5c480ea031d5c9fb0d95ff7acd6))
* **ui:** add Short/Deep Now return view preference ([#342](https://github.com/uniskela/adhd-hub/issues/342)) ([33fcee6](https://github.com/uniskela/adhd-hub/commit/33fcee68712321d0dd6f4f898e14a8a5a1464935))
* **ui:** add Web Share Target into Save a thought ([#341](https://github.com/uniskela/adhd-hub/issues/341)) ([bd54e17](https://github.com/uniskela/adhd-hub/commit/bd54e172fce1bba43e963d618f24ce9b0131f3e6))
* **wiki:** reversibly compact long PROGRESS History sections ([#339](https://github.com/uniskela/adhd-hub/issues/339)) ([c1ee283](https://github.com/uniskela/adhd-hub/commit/c1ee283b7df5c30be14d16484b2b71485f185fcb))


### Bug Fixes

* **clock-off:** harden override lifecycle and prefs recovery ([#347](https://github.com/uniskela/adhd-hub/issues/347)) ([c6bd4d1](https://github.com/uniskela/adhd-hub/commit/c6bd4d1db9e60da98bd5f0788541d9e6dbeebffe))
* **connect:** keep CLI sessions reconnectable and harden OpenClaw pairing ([#354](https://github.com/uniskela/adhd-hub/issues/354)) ([ddfaec9](https://github.com/uniskela/adhd-hub/commit/ddfaec92a0a686742acea75e0a8662f03fb19ac8))
* **connect:** simplify MCP diagnostic control flow ([#357](https://github.com/uniskela/adhd-hub/issues/357)) ([670b0ce](https://github.com/uniskela/adhd-hub/commit/670b0cea546ea11faecca2bc8b396583e4cf4b62))
* **connect:** verify agent MCP authentication and preserve registrations ([#356](https://github.com/uniskela/adhd-hub/issues/356)) ([285dc21](https://github.com/uniskela/adhd-hub/commit/285dc21981369ee1e9443ac772e90c83b8fd3643))
* **deps:** bump working Python and GitHub Actions deps ([#358](https://github.com/uniskela/adhd-hub/issues/358)) ([87c2e16](https://github.com/uniskela/adhd-hub/commit/87c2e165dfdcec788fee3f159323d91eaba3c0c1))
* **ui:** connect agent selection to MCP setup commands ([#359](https://github.com/uniskela/adhd-hub/issues/359)) ([02d8008](https://github.com/uniskela/adhd-hub/commit/02d8008bcec2f2d7e32c4c400c8bd8ada6df595b))
* **ui:** prevent Projects dropdown clipping ([#348](https://github.com/uniskela/adhd-hub/issues/348)) ([35f23f7](https://github.com/uniskela/adhd-hub/commit/35f23f76cf4b4161b039fa4a035a689d9c2b2caf))
* **ui:** revalidate shell JS so module graphs cannot skew ([#355](https://github.com/uniskela/adhd-hub/issues/355)) ([2e784d2](https://github.com/uniskela/adhd-hub/commit/2e784d27fc1416c7c6a3b355a921d096fb433526))


### Documentation

* add responsive Product Hunt badge to README ([#330](https://github.com/uniskela/adhd-hub/issues/330)) ([0d31c83](https://github.com/uniskela/adhd-hub/commit/0d31c83af4dd7dc63e994b56e8d57131846f4e56))

## [0.21.1](https://github.com/uniskela/adhd-hub/compare/v0.21.0...v0.21.1) (2026-10-09)


### Bug Fixes

* **docs:** separate public, internal and agent documentation ([#325](https://github.com/uniskela/adhd-hub/issues/325)) ([e6fd8da](https://github.com/uniskela/adhd-hub/commit/e6fd8da0d958588146444c0a6b8856bc459a4b9f))

## [0.21.0](https://github.com/uniskela/adhd-hub/compare/v0.20.2...v0.21.0) (2026-10-08)


### Features

* **clock-off:** add opt-in backend schedule and MCP wind-down guidance ([#322](https://github.com/uniskela/adhd-hub/issues/322)) ([e2656cc](https://github.com/uniskela/adhd-hub/commit/e2656cc5e99fc4cc8217e466efb4d3b649b533a2))
* **continuity:** add advisory return-cue coaching ([#317](https://github.com/uniskela/adhd-hub/issues/317)) ([1be8380](https://github.com/uniskela/adhd-hub/commit/1be8380b1b5be34dd6536cd21378f0ae8655976a))
* **continuity:** add duplicate review and safe local thread merges ([#312](https://github.com/uniskela/adhd-hub/issues/312)) ([57a228f](https://github.com/uniskela/adhd-hub/commit/57a228f610fffc0f0c69f799c56d21fb4ce1b3ec))
* non-destructive sample data load and remove ([#305](https://github.com/uniskela/adhd-hub/issues/305)) ([61e5286](https://github.com/uniskela/adhd-hub/commit/61e5286a031b9a9ce875ee3646634acc3781e266))
* **ui:** add Clock-Off settings and a quiet Now status ([#323](https://github.com/uniskela/adhd-hub/issues/323)) ([7c27259](https://github.com/uniskela/adhd-hub/commit/7c2725951f13724131e79897f59a2f2e48f10471))
* **ui:** coach return cues without blocking pause ([#320](https://github.com/uniskela/adhd-hub/issues/320)) ([898b0a6](https://github.com/uniskela/adhd-hub/commit/898b0a66f8997c7ba3ae955186a77b85509565c6))
* **ui:** review possible thread overlap before any merge ([#315](https://github.com/uniskela/adhd-hub/issues/315)) ([94882a6](https://github.com/uniskela/adhd-hub/commit/94882a6b309b7189eeaa275688d1fe45f1e14ab4))


### Bug Fixes

* **ci:** enforce locked installs and keep uv.lock in step with releases ([#311](https://github.com/uniskela/adhd-hub/issues/311)) ([1e5ea5a](https://github.com/uniskela/adhd-hub/commit/1e5ea5a04468ac5116da4c8d868f36c6fdfd2f11)), closes [#102](https://github.com/uniskela/adhd-hub/issues/102)
* **mcp:** publish usable schemas and compatible typed outputs ([#318](https://github.com/uniskela/adhd-hub/issues/318)) ([78d3dec](https://github.com/uniskela/adhd-hub/commit/78d3decc1a91083b28ac38fdf67a1c69c190a09b))
* **skills:** make completion.ready an exclusive end-of-task rule ([#321](https://github.com/uniskela/adhd-hub/issues/321)) ([7ca8939](https://github.com/uniskela/adhd-hub/commit/7ca8939c950e3bac765f3a6cae5bb769b5c6a1ee))
* stop mark_done retry loops on unfinished Hub threads ([2e85414](https://github.com/uniskela/adhd-hub/commit/2e85414522d043e21d224b9e4205e27e8333b1cb))


### Documentation

* add Context7 guidance for AI coding agents ([#313](https://github.com/uniskela/adhd-hub/issues/313)) ([19440ae](https://github.com/uniskela/adhd-hub/commit/19440aebbf74c4bb2126efd25d467541babc6cbf))
* make wiki guides easier to scan and follow ([#302](https://github.com/uniskela/adhd-hub/issues/302)) ([0221ae0](https://github.com/uniskela/adhd-hub/commit/0221ae09c854bbe8b72c81c4d34c085eac238f15))
* stamp README and roadmap for v0.20.2 ([#298](https://github.com/uniskela/adhd-hub/issues/298)) ([51a7f1f](https://github.com/uniskela/adhd-hub/commit/51a7f1f01afd1f5c0c1c4749bc9cdb679f312267))

## [0.20.2](https://github.com/uniskela/adhd-hub/compare/v0.20.1...v0.20.2) (2026-10-04)


### Bug Fixes

* **connect:** repair shell PATH and verify companion installs ([#294](https://github.com/uniskela/adhd-hub/issues/294)) ([c89e268](https://github.com/uniskela/adhd-hub/commit/c89e268f4402a3e16899a333811e230b29318c33))

## [0.20.1](https://github.com/uniskela/adhd-hub/compare/v0.20.0...v0.20.1) (2026-10-03)


### Bug Fixes

* **connect:** write the RTK Claude hook without a prompt and warn when rtk is off PATH ([#293](https://github.com/uniskela/adhd-hub/issues/293)) ([4939dbc](https://github.com/uniskela/adhd-hub/commit/4939dbcafe04da59658a31c3bb5f96b23e156f51))
* **ui:** full-width My work, full-height reader, steady list on tab focus and ignorable sources ([#291](https://github.com/uniskela/adhd-hub/issues/291)) ([c918932](https://github.com/uniskela/adhd-hub/commit/c918932b6f641583f97f928ddf4714a6979b1c5e))

## [0.20.0](https://github.com/uniskela/adhd-hub/compare/v0.19.0...v0.20.0) (2026-10-03)


### Features

* add Ponytail and Humanizer as opt-in third-party companions ([#282](https://github.com/uniskela/adhd-hub/issues/282)) ([e1c4279](https://github.com/uniskela/adhd-hub/commit/e1c4279f7f83d4d29b3fd4d74550c90962ae5233))
* Settings skills scope and select-all companions ([#280](https://github.com/uniskela/adhd-hub/issues/280)) ([fe32135](https://github.com/uniskela/adhd-hub/commit/fe32135ae90f0356df209897b8d09e60603f1fd6))
* **ui:** calm foundations and sidebar shell ([#283](https://github.com/uniskela/adhd-hub/issues/283)) ([dd6a059](https://github.com/uniskela/adhd-hub/commit/dd6a059fa4dc5b617c605d6d695c28df604f17a1))
* **ui:** calm My work with Needs you, compact projects and a click-to-open reader ([#285](https://github.com/uniskela/adhd-hub/issues/285)) ([226abbc](https://github.com/uniskela/adhd-hub/commit/226abbc8d6a02f3f5366c14c4b89663d0b050cad))
* **ui:** calm Now screen with inline pause and gentle checks ([#284](https://github.com/uniskela/adhd-hub/issues/284)) ([e8e41b6](https://github.com/uniskela/adhd-hub/commit/e8e41b637a6f3767c1e17af943b112473b100c4b))
* **ui:** calm Progress with a validated 14-day chart, table view and rank card ([#286](https://github.com/uniskela/adhd-hub/issues/286)) ([24ac96b](https://github.com/uniskela/adhd-hub/commit/24ac96b3c53083648d744119b53fa2bf2913b496))
* **ui:** calm Settings with plain section names, label-left rows and Advanced folds ([#287](https://github.com/uniskela/adhd-hub/issues/287)) ([f03c5e8](https://github.com/uniskela/adhd-hub/commit/f03c5e85fa05b068959d00e03b54f819e6ad2a1a))
* **ui:** calm sign in, one dialog pattern, tidier toasts and an accessibility pass ([#288](https://github.com/uniskela/adhd-hub/issues/288)) ([e5fc4f2](https://github.com/uniskela/adhd-hub/commit/e5fc4f2d414fe1a158e202047dd4d3339f2df208))


### Bug Fixes

* clear uv build cache for Trivy and bump PyJWT ([#275](https://github.com/uniskela/adhd-hub/issues/275)) ([f48d51d](https://github.com/uniskela/adhd-hub/commit/f48d51d5e27acb9a0f8fc238dd1040e01677bd6c))
* install RTK binary without brew or --agents ([#277](https://github.com/uniskela/adhd-hub/issues/277)) ([0aa1859](https://github.com/uniskela/adhd-hub/commit/0aa1859f0d837cb0abc5ecbfbd5becf93b9306d7))
* soft-warn when connect lacks npx for skills installs ([#272](https://github.com/uniskela/adhd-hub/issues/272)) ([0434aa1](https://github.com/uniskela/adhd-hub/commit/0434aa11d1e48fd57d8a1c16ca183ec8fbb5989e))
* **ui:** include Ponytail and Humanizer in Helpful extras Select all ([#290](https://github.com/uniskela/adhd-hub/issues/290)) ([c013b0f](https://github.com/uniskela/adhd-hub/commit/c013b0f63bdfb12077ef3d282306b079c4550e0e))


### Documentation

* add Continuity guard to nav and stamp v0.19.0 ([#269](https://github.com/uniskela/adhd-hub/issues/269)) ([a88f510](https://github.com/uniskela/adhd-hub/commit/a88f5108be85a98ea220bbb28367938fbd6886f1))

## [0.19.0](https://github.com/uniskela/adhd-hub/compare/v0.18.0...v0.19.0) (2026-09-29)


### Features

* add agent continuity guard and Cursor lifecycle hooks ([b25bf38](https://github.com/uniskela/adhd-hub/commit/b25bf38de9b91e3f4ec8e2c6fc3ce8ead3b37220))
* add agent continuity guard and Cursor lifecycle hooks ([70e89df](https://github.com/uniskela/adhd-hub/commit/70e89dfe78947c1285c7f8abaeb381b843005f57))
* add thin multi-agent continuity-guard adapters ([#268](https://github.com/uniskela/adhd-hub/issues/268)) ([af1dec7](https://github.com/uniskela/adhd-hub/commit/af1dec720c5257f718e42cfe4e0d2a8d73b8ad47))
* harden Hub skills and add deterministic project-sync ([#263](https://github.com/uniskela/adhd-hub/issues/263)) ([9ef6375](https://github.com/uniskela/adhd-hub/commit/9ef63755a42cccc1fb6b21fbc924959dbb8d30a2))


### Bug Fixes

* address CodeRabbit findings on continuity guard ([8058301](https://github.com/uniskela/adhd-hub/commit/80583015b8bab497c767daeac4e34850aac1fae2))
* keep guard wrapper when hooks.json uninstall fails ([9fe008f](https://github.com/uniskela/adhd-hub/commit/9fe008f8d05410643b43ee93145f20ae4d964d9b))
* keep wrapper when hooks event shape is invalid ([f60ded4](https://github.com/uniskela/adhd-hub/commit/f60ded44ab36299c5c36fb21aad61ab330137f6b))


### Documentation

* add Project sync to the docs nav ([#267](https://github.com/uniskela/adhd-hub/issues/267)) ([ba871d3](https://github.com/uniskela/adhd-hub/commit/ba871d352edd5a3b651a8a4f84486a7a2a0a27e5))
* stamp README and roadmap for v0.18.0 ([#261](https://github.com/uniskela/adhd-hub/issues/261)) ([58ce943](https://github.com/uniskela/adhd-hub/commit/58ce943859103d9056c82b472667d6b0676163a7))

## [0.18.0](https://github.com/uniskela/adhd-hub/compare/v0.17.0...v0.18.0) (2026-09-27)


### Features

* **next-up:** calm cross-project ranking for overview and Help me choose ([#240](https://github.com/uniskela/adhd-hub/issues/240)) ([9ec536e](https://github.com/uniskela/adhd-hub/commit/9ec536e9cd2c8169c3ec98b988b87335c7029f19))
* **triage:** soft still-relevant confirm and snooze for stale threads ([#236](https://github.com/uniskela/adhd-hub/issues/236)) ([d046f58](https://github.com/uniskela/adhd-hub/commit/d046f58405b530ba4be06e210fc594c1c59e6a0d))
* **ui:** calm PWA update toast with Refresh ([#241](https://github.com/uniskela/adhd-hub/issues/241)) ([efb9acc](https://github.com/uniskela/adhd-hub/commit/efb9acc3288dbc9e52fdfc0af11583f09f779ded))


### Bug Fixes

* **ui:** hide undo status history from My work scan lines ([#250](https://github.com/uniskela/adhd-hub/issues/250)) ([b874683](https://github.com/uniskela/adhd-hub/commit/b874683a27f3ea01cb453610af814d83474342c7))
* **ui:** Now title string + undo Done toast ([#238](https://github.com/uniskela/adhd-hub/issues/238)) ([c018182](https://github.com/uniskela/adhd-hub/commit/c018182ecfc21390186fe88706c156b72fc5ee28))
* **ui:** stack Quiet check-in banner instead of flexing it into one row ([#252](https://github.com/uniskela/adhd-hub/issues/252)) ([e1b5c72](https://github.com/uniskela/adhd-hub/commit/e1b5c720aa69cc399f16576066d0f2240ece208c))
* **ui:** toast stack overlap and Quiet check-in triage layout ([#246](https://github.com/uniskela/adhd-hub/issues/246)) ([1b67410](https://github.com/uniskela/adhd-hub/commit/1b674103a97451e55ff913105f5382b1251a8da4))
* **ui:** UI/UX audit fixes — mobile notes reader, keyboard reorder, AI settings tab ([#251](https://github.com/uniskela/adhd-hub/issues/251)) ([fa15d57](https://github.com/uniskela/adhd-hub/commit/fa15d570797aead28e20145e6ba0c5e49a5c8f90))


### Documentation

* stamp README and roadmap for v0.17.0 / Wave 7 slices ([#244](https://github.com/uniskela/adhd-hub/issues/244)) ([a5ee572](https://github.com/uniskela/adhd-hub/commit/a5ee572f02fbecda41bb09c9fd45c1ff28b3f4f0))

## [0.17.0](https://github.com/uniskela/adhd-hub/compare/v0.16.1...v0.17.0) (2026-09-25)


### Features

* **ai:** opt-in auto scan review and notes summarise with hash drift ([#230](https://github.com/uniskela/adhd-hub/issues/230)) ([0da6d91](https://github.com/uniskela/adhd-hub/commit/0da6d91231607433910598eb5d28fde85fb1b976))
* **projects:** show descendant threads when selecting a parent ([#229](https://github.com/uniskela/adhd-hub/issues/229)) ([e2535ed](https://github.com/uniskela/adhd-hub/commit/e2535edef11e1afa222b59183a9608ab1b9fecb9))


### Bug Fixes

* preserve Hub data across Docker upgrades ([#222](https://github.com/uniskela/adhd-hub/issues/222)) ([c048529](https://github.com/uniskela/adhd-hub/commit/c048529825acb1e650afd16a32aea2d9b4fd98da))


### Documentation

* catch up README and roadmap after v0.16.1 ([#223](https://github.com/uniskela/adhd-hub/issues/223)) ([3a894e4](https://github.com/uniskela/adhd-hub/commit/3a894e486c23d8b5402aa6a31e61668c088566fa))
* stamp README and roadmap at v0.16.2 ([#233](https://github.com/uniskela/adhd-hub/issues/233)) ([b7075b8](https://github.com/uniskela/adhd-hub/commit/b7075b8115df664d3b1c4f8e4031bd79cabb9be7))

## [0.16.1](https://github.com/uniskela/adhd-hub/compare/v0.16.0...v0.16.1) (2026-09-24)


### Bug Fixes

* **ui:** guard rewrite-all against double-run and fake 0/N ([#216](https://github.com/uniskela/adhd-hub/issues/216)) ([ff1cdbb](https://github.com/uniskela/adhd-hub/commit/ff1cdbbafa4740d0c8323443f2150edaf50ecfe3))

## [0.16.0](https://github.com/uniskela/adhd-hub/compare/v0.15.0...v0.16.0) (2026-09-24)


### Features

* **ai:** base URL presets and replace models on load ([#181](https://github.com/uniskela/adhd-hub/issues/181)) ([f4c4b4d](https://github.com/uniskela/adhd-hub/commit/f4c4b4d6faa57a9f6d71dab1fe45dae93a4d83af))
* **ai:** opt-in local LLM thread scan-lines ([#161](https://github.com/uniskela/adhd-hub/issues/161)) ([80f77b5](https://github.com/uniskela/adhd-hub/commit/80f77b56379c7c6d73110b531c00a252c87d2d23))
* **ai:** rewrite all project scan lines and full-width cards ([#199](https://github.com/uniskela/adhd-hub/issues/199)) ([2762270](https://github.com/uniskela/adhd-hub/commit/2762270899aef0349538f0bd582ef9946a2abdb2))
* **ai:** Settings UI and manual scan-line rewrite ([#173](https://github.com/uniskela/adhd-hub/issues/173)) ([2d63d46](https://github.com/uniskela/adhd-hub/commit/2d63d46f29ff84d69762da32bcfcd9a4a1b660c2))
* **ai:** Test & Load Models in AI settings ([#175](https://github.com/uniskela/adhd-hub/issues/175)) ([2a71c79](https://github.com/uniskela/adhd-hub/commit/2a71c79f285221c1c3da9ea87749eb14b2875549))
* **notes:** AI Summarise card on notes reader ([#207](https://github.com/uniskela/adhd-hub/issues/207)) ([c05e1ea](https://github.com/uniskela/adhd-hub/commit/c05e1ea3817f25f3304133b0406bfbf694edd0e6))
* **projects:** Notion-style parent/child hierarchy in Projects rail ([#182](https://github.com/uniskela/adhd-hub/issues/182)) ([deaccc7](https://github.com/uniskela/adhd-hub/commit/deaccc7e7750a5061c3267a677cf3516a4be1296))
* **projects:** organisation / no-repository project option ([#198](https://github.com/uniskela/adhd-hub/issues/198)) ([9ffd00b](https://github.com/uniskela/adhd-hub/commit/9ffd00b6ef682f521b68ea72d0d8f975c8582d3a))
* **projects:** Wave 6 organiser suggestions with confirm ([#162](https://github.com/uniskela/adhd-hub/issues/162)) ([f85faac](https://github.com/uniskela/adhd-hub/commit/f85faac738340ca3d93051a826f707dffca1da1d))
* **projects:** Wave 6 tags, filters and last-touch cues ([#160](https://github.com/uniskela/adhd-hub/issues/160)) ([15f1700](https://github.com/uniskela/adhd-hub/commit/15f1700756634b49329cfdbf45f4b3b7f2559461))
* **projects:** wider rail, mobile drawer, and DnD nesting ([#187](https://github.com/uniskela/adhd-hub/issues/187)) ([16e235d](https://github.com/uniskela/adhd-hub/commit/16e235df5c6c764025e153dd3cb501ca6c23a0a5))
* **ui:** cycle Appearance themes with one header click ([#172](https://github.com/uniskela/adhd-hub/issues/172)) ([35c05d3](https://github.com/uniskela/adhd-hub/commit/35c05d341af191b1671f5f9bf58d442814b2181a))
* **ui:** improve mobile My Work and Projects UX ([#197](https://github.com/uniskela/adhd-hub/issues/197)) ([bd65d24](https://github.com/uniskela/adhd-hub/commit/bd65d247673984e8527d376ab2479db3526986d6))
* **ui:** personalize colours and simplify workspace navigation ([#178](https://github.com/uniskela/adhd-hub/issues/178)) ([18c02ee](https://github.com/uniskela/adhd-hub/commit/18c02ee94798de0c0dbbb578b6ea54cea9215010))
* **ui:** Wave 6 heuristic thread scan-lines ([#159](https://github.com/uniskela/adhd-hub/issues/159)) ([1b7cc81](https://github.com/uniskela/adhd-hub/commit/1b7cc8187df53b83b65fb253549e125cab9ef216))


### Bug Fixes

* **ai:** clearer Gemini chat 404 diagnostics ([#188](https://github.com/uniskela/adhd-hub/issues/188)) ([a1f6172](https://github.com/uniskela/adhd-hub/commit/a1f617269248a633daec117d19eb7b889f56bb9b))
* **ai:** preset restore matching and 15s default timeout ([#191](https://github.com/uniskela/adhd-hub/issues/191)) ([20de5f6](https://github.com/uniskela/adhd-hub/commit/20de5f65c0e88ccc7123739027b38f1576cac465))
* **ai:** reject low-quality scan lines and prefer heuristic ([#190](https://github.com/uniskela/adhd-hub/issues/190)) ([9c1307d](https://github.com/uniskela/adhd-hub/commit/9c1307dca1f68af55ce657354b13ec077caa71f5))
* **ai:** strip models/ prefix for Gemini OpenAI-compat ([#184](https://github.com/uniskela/adhd-hub/issues/184)) ([fe6d6c0](https://github.com/uniskela/adhd-hub/commit/fe6d6c041e5e1c4f4d548336f90fb2315dc6f3a3))
* **ui:** keep projects drawer open after DnD ([#211](https://github.com/uniskela/adhd-hub/issues/211)) ([88556f6](https://github.com/uniskela/adhd-hub/commit/88556f61f5451fec34283a33994f14d980f1bd82))
* **ui:** mobile menus, notes Focus, rewrite toast, drawer DnD ([#209](https://github.com/uniskela/adhd-hub/issues/209)) ([bfd9801](https://github.com/uniskela/adhd-hub/commit/bfd980118a49c311a432d7f80ede1265da9d1e27))
* **ui:** refine dashboard hierarchy and responsive navigation ([#169](https://github.com/uniskela/adhd-hub/issues/169)) ([fcdbd28](https://github.com/uniskela/adhd-hub/commit/fcdbd289fbac6a85edbdea777bf98faef8f75669))
* **ui:** tab counts, rewrite toast, and rail grips ([#206](https://github.com/uniskela/adhd-hub/issues/206)) ([b0ba81a](https://github.com/uniskela/adhd-hub/commit/b0ba81a6bd8733143a56c8e8239e852a06ceec15))
* **ui:** tighten rail grip spacing and two-line scan clamps ([#202](https://github.com/uniskela/adhd-hub/issues/202)) ([76d0af1](https://github.com/uniskela/adhd-hub/commit/76d0af1e0147d1f55f3996fdd4c10ed3b4edd59f))
* **ui:** use styled select for AI Model dropdown ([#177](https://github.com/uniskela/adhd-hub/issues/177)) ([5266bb8](https://github.com/uniskela/adhd-hub/commit/5266bb8b94b5b6eeb14525e7ce58f3cd4a0bc81f))


### Documentation

* catch up README and roadmap for v0.15.0 ([#156](https://github.com/uniskela/adhd-hub/issues/156)) ([5a7bf59](https://github.com/uniskela/adhd-hub/commit/5a7bf591587f590e1b7d149f4db1e701f839b0b6))
* catch up README and roadmap for v0.16.0 ([#167](https://github.com/uniskela/adhd-hub/issues/167)) ([0768675](https://github.com/uniskela/adhd-hub/commit/0768675285442b024fccb1c1b8f37508a4f392e0))

## [0.15.0](https://github.com/uniskela/adhd-hub/compare/v0.14.0...v0.15.0) (2026-09-23)


### Features

* **events:** Foundation B3 activity ledger, SSE & sync health ([#152](https://github.com/uniskela/adhd-hub/issues/152)) ([02ffac9](https://github.com/uniskela/adhd-hub/commit/02ffac99a277783c703dd411331c8130ba4c2c05))


### Documentation

* catch up Notes and roadmap for v0.14.0 ([#151](https://github.com/uniskela/adhd-hub/issues/151)) ([c451a32](https://github.com/uniskela/adhd-hub/commit/c451a32cb1e5b2695a6ad40fa23ba45c299368b3))
* pin README docker examples to v0.14.0 ([#149](https://github.com/uniskela/adhd-hub/issues/149)) ([8186977](https://github.com/uniskela/adhd-hub/commit/8186977a762e0ebae95645ce47a7ad90cb1d5af5)), closes [#148](https://github.com/uniskela/adhd-hub/issues/148)

## [0.14.0](https://github.com/uniskela/adhd-hub/compare/v0.13.0...v0.14.0) (2026-09-22)


### Features

* **notes:** ADHD-friendly Notes & context reader ([#136](https://github.com/uniskela/adhd-hub/issues/136)) ([#145](https://github.com/uniskela/adhd-hub/issues/145)) ([0da2b69](https://github.com/uniskela/adhd-hub/commit/0da2b694835e44d3b52380af1fda69a35788f503))


### Bug Fixes

* **ui:** My Work midnight Updated / Source stamps ([#140](https://github.com/uniskela/adhd-hub/issues/140)) ([0975641](https://github.com/uniskela/adhd-hub/commit/097564130d1c903baa41b46822d61dcab9c44c96))


### Documentation

* add version-aware publication metadata ([#127](https://github.com/uniskela/adhd-hub/issues/127)) ([45997b6](https://github.com/uniskela/adhd-hub/commit/45997b63db350f84310d123126a0c1038e0772f8))
* Foundation B3 kickoff for [#75](https://github.com/uniskela/adhd-hub/issues/75) ([#138](https://github.com/uniskela/adhd-hub/issues/138)) ([10237f8](https://github.com/uniskela/adhd-hub/commit/10237f80936e5c73f05a66218ce4584521df298e))
* pin README docker examples to v0.13.0 ([ea475aa](https://github.com/uniskela/adhd-hub/commit/ea475aaf9144a5423efde472cd36b36bbd7b4864))

## [0.13.0](https://github.com/uniskela/adhd-hub/compare/v0.12.1...v0.13.0) (2026-09-17)


### Features

* enrich stale thread nudges with CTAs ([63f96b3](https://github.com/uniskela/adhd-hub/commit/63f96b3e26c6f5e746287c57f36248503bbdcc52))
* enrich stale thread nudges with CTAs ([5576fae](https://github.com/uniskela/adhd-hub/commit/5576fae31f25adfd512312a2cb4644986cd1a9dd))


### Bug Fixes

* **ui:** consume thread deep link after login ([2c902d0](https://github.com/uniskela/adhd-hub/commit/2c902d0c5478e65edc65d99fa53243ddfb41e598))


### Documentation

* align public roadmap with current tracker ([d25b68a](https://github.com/uniskela/adhd-hub/commit/d25b68a0308371c48301a5d51e97f7fd9186eac1))
* clarify public URL browser links ([7b9b30f](https://github.com/uniskela/adhd-hub/commit/7b9b30ffeb884e2dc0941e0c15889d06d0198ecc))
* describe stale nudge CTAs ([aec2cdf](https://github.com/uniskela/adhd-hub/commit/aec2cdf4b281d252dc0b00471d1c549689fcf3b1))

## [0.12.1](https://github.com/uniskela/adhd-hub/compare/v0.12.0...v0.12.1) (2026-09-15)


### Bug Fixes

* **mcp:** clarify tool guidance and stdio coverage ([34e0b4f](https://github.com/uniskela/adhd-hub/commit/34e0b4fa38f01d50c02f67a6861382808fb60141))
* target main agent in OpenClaw hooks ([b23509f](https://github.com/uniskela/adhd-hub/commit/b23509f20b74a39f9f48c7f338df59dcfd370f43))
* target main agent in OpenClaw hooks ([341d4f0](https://github.com/uniskela/adhd-hub/commit/341d4f0aa188cbfb4ebfb3295e83c96347da6120))


### Documentation

* define MCP tool quality improvements ([9d2acda](https://github.com/uniskela/adhd-hub/commit/9d2acda32efa2057c72547437b09c42f4d343fbd))
* explain OpenClaw hook token setup ([2d880e2](https://github.com/uniskela/adhd-hub/commit/2d880e2c8db07a616a9b55716e6c9fe3dfe70382))
* explain OpenClaw hook token setup ([615f237](https://github.com/uniskela/adhd-hub/commit/615f23721b6c85bf0be15c92c9c364bc4c008979))
* **mcp:** improve agent-facing tool guidance ([bd9ce6f](https://github.com/uniskela/adhd-hub/commit/bd9ce6fac316b5a5333dede17d251140fd1dbb90))
* plan MCP tool quality work ([01f0cf3](https://github.com/uniskela/adhd-hub/commit/01f0cf3173d2ccaf4d8d194bc0bf8cdcfd6a0d4e))
* show env-backed OpenClaw hook token ([99f3378](https://github.com/uniskela/adhd-hub/commit/99f33785b9ca79564bff8ceefa1fdf0fd0fcb6e1))

## [0.12.0](https://github.com/uniskela/adhd-hub/compare/v0.11.0...v0.12.0) (2026-09-14)


### Features

* add stdio MCP transport ([5491530](https://github.com/uniskela/adhd-hub/commit/549153068210fc5cd7e7a9016e748ef705377091))
* add stdio MCP transport ([226a46c](https://github.com/uniskela/adhd-hub/commit/226a46c2b30ed22020f9a678d640a1b28444074e))


### Bug Fixes

* **forge:** allow blocked reason source projection ([435ad57](https://github.com/uniskela/adhd-hub/commit/435ad57cdb9b0e1aa444a2b7b0ad5bb3f89ee2f3))
* **forge:** import issue progress into structured threads ([7da427d](https://github.com/uniskela/adhd-hub/commit/7da427d98d06228f446b9a648f144d034d986e1f))
* **forge:** import issue progress into structured threads ([aa54c17](https://github.com/uniskela/adhd-hub/commit/aa54c17b7d7674c1bcc458fcf653635efa62ce0f))
* **oauth:** support remote gateway loopback callbacks ([c9ee491](https://github.com/uniskela/adhd-hub/commit/c9ee491df5a4452ecea73721fb460f8ba0450a43))
* **oauth:** support remote gateway loopback callbacks ([b7f2c9f](https://github.com/uniskela/adhd-hub/commit/b7f2c9f4261c8fb6cfd3a2558873de93ce562960))

## [0.11.0](https://github.com/uniskela/adhd-hub/compare/v0.10.1...v0.11.0) (2026-09-14)


### Features

* refresh imported forge threads ([4c4fbc3](https://github.com/uniskela/adhd-hub/commit/4c4fbc3c5211fc6d5f38b041aff7f708b611d4e8))
* refresh imported forge threads ([da194fe](https://github.com/uniskela/adhd-hub/commit/da194fe17e1ae2efe08237bbe6907b6f8d30c3c8))


### Bug Fixes

* **oauth:** complete browser consent redirect ([f237c46](https://github.com/uniskela/adhd-hub/commit/f237c46dffe57a5cb55a93c7cf4f6774caae479f))
* **oauth:** complete browser consent redirect ([42c354c](https://github.com/uniskela/adhd-hub/commit/42c354c1199f24d01a542e3a2f2b824e4542e2b9))

## [0.10.1](https://github.com/uniskela/adhd-hub/compare/v0.10.0...v0.10.1) (2026-09-14)


### Bug Fixes

* add responsive notes reader ([03b90d9](https://github.com/uniskela/adhd-hub/commit/03b90d97b7209e062a6fc7ea142553c06b66fd2a))
* isolate installer download stdin ([d2558a4](https://github.com/uniskela/adhd-hub/commit/d2558a47ea3879ead4e69645cbd87175c3e9888d))
* isolate streamed installer stdin ([b7c9787](https://github.com/uniskela/adhd-hub/commit/b7c978735c2e113e8a6b38e48f97558d5cc88bcd))
* keep notes reader inside viewport ([f978052](https://github.com/uniskela/adhd-hub/commit/f97805292298b7d50e64414e910a2c2279787bdc))
* make forge renames idempotent ([4ab97ad](https://github.com/uniskela/adhd-hub/commit/4ab97ad70ba63fb8147219b8aef64bae2040c810))
* prepare v0.10.1 reliability and reader updates ([4e50587](https://github.com/uniskela/adhd-hub/commit/4e50587600240134f36fb346dc02e8884a613b20))
* restore quality baseline and retire destructive UI generation ([ca8932d](https://github.com/uniskela/adhd-hub/commit/ca8932d502699e4cbf375aeb68468e04bc13f3bf))
* stop redundant forge file commits ([e5d8f35](https://github.com/uniskela/adhd-hub/commit/e5d8f35db55a9ec571f9b43681eae52fd43cbd28))
* widen expanded notes content ([5ba3943](https://github.com/uniskela/adhd-hub/commit/5ba39433d7d32ef04234974f425f57ee450eaa9c))


### Documentation

* align improvement roadmap with current main ([ea3ecfa](https://github.com/uniskela/adhd-hub/commit/ea3ecfa8be876269099bff50114e61bab8683e0b))
* plan v0.10.1 forge and installer fixes ([541c24c](https://github.com/uniskela/adhd-hub/commit/541c24c7bc215f8fded085b4b49858c478a7b70d))
* refresh current roadmap sequence ([1db9d89](https://github.com/uniskela/adhd-hub/commit/1db9d89521ad67af79cebd11d4872d4997553b3b))

## [0.10.0](https://github.com/uniskela/adhd-hub/compare/v0.9.1...v0.10.0) (2026-09-13)


### Features

* **forge:** queue sync jobs, batch wiki commits, clarify 403 soft-fail ([22d1b35](https://github.com/uniskela/adhd-hub/commit/22d1b3530912edbd8efd3b5dfd14f06f9e923b74))


### Bug Fixes

* **agents:** stabilize env-check guidance under worktree races ([1ad57db](https://github.com/uniskela/adhd-hub/commit/1ad57db68401aa7333ae7df7c5a4cf007af17db7))
* **cli:** use OS truststore for Hub HTTPS on Windows ([0b64a01](https://github.com/uniskela/adhd-hub/commit/0b64a016c9b5ab712f0b80db159a46d908d4e519))
* **env-check:** report local skill CLIs and graphify cloud caveat ([64dde44](https://github.com/uniskela/adhd-hub/commit/64dde44b0cfa30a76db353a1c9fd29574b684fb7))
* **forge:** parse forge hostnames instead of URL substring checks ([d9b8b53](https://github.com/uniskela/adhd-hub/commit/d9b8b5372301ba41bc99fb79270fbbfb525c88df))
* **forge:** soft-fail issue discovery on per-repo 404 ([01509d1](https://github.com/uniskela/adhd-hub/commit/01509d1ac3d4400d35c555cf47304eeadd88d77f))
* **release:** restore Release Please after missing v0.9.1 tag ([e7a57bf](https://github.com/uniskela/adhd-hub/commit/e7a57bf6883f2a5bb0a56b120b726c829e193ed3))
* **skills:** restore env-check cloud local-CLI guidance ([4193328](https://github.com/uniskela/adhd-hub/commit/4193328b9eb5812033e03a51f054372ef1d12fc8))
* **ui:** reset non-GitHub web URL when switching provider to GitHub ([b82a079](https://github.com/uniskela/adhd-hub/commit/b82a079b6d8f44e7791c55351b8dfdaa8e452fc1))


### Documentation

* **agents:** env-check skill + cloud local-CLI caveats ([bf4c589](https://github.com/uniskela/adhd-hub/commit/bf4c5898193c989a587ac43f9e1a2db1fbc2e86f))
* **graphify:** revert Hub/cloud caveats from skill and rule ([b39301c](https://github.com/uniskela/adhd-hub/commit/b39301c02b0b83942edbcac1de87cffeaa22ff03))
* **skills:** align projects skill with env-check Hub fallback ([d9198e4](https://github.com/uniskela/adhd-hub/commit/d9198e4cd9f1150be133618328f0c6fe9581d03a))

## [0.9.1](https://github.com/uniskela/adhd-hub/compare/v0.9.0...v0.9.1) (2026-09-13)

### Features

* **ui:** forge field tips, example ghosts, effective import policy, Progress day hover
* **install:** interactive Astral `uv` + CLI bootstrap (TTY / `ADHD_HUB_INSTALL_UV=1`)
* **docs:** Default profile vs project repo, import policies, GitHub App vs PAT FAQ

### Bug Fixes

* **install:** re-running `install.sh` / `install.ps1` refreshes an existing `adhd-hub` CLI from this Hub’s wheel
* **install:** `uv tool install --force` so leftover `adhd-hub` shims do not block re-bootstrap
* **forge:** Test connection accepts draft/unsaved profiles (probe only)
* **forge:** normalize owner/repo URLs on save; honest Sync toast when policy is manual

## [0.9.0](https://github.com/uniskela/adhd-hub/compare/v0.8.0...v0.9.0) (2026-09-12)


### Features

* **ui:** add per-project Sync forge in project settings ([2018b7a](https://github.com/uniskela/adhd-hub/commit/2018b7a3c0ad20ed5c739ce1958fb04ef2739120))


### Bug Fixes

* **forge:** keep wiki PROGRESS.md on Hub memory repo only ([b3b9399](https://github.com/uniskela/adhd-hub/commit/b3b939911557f9f5a3a2629188884066b281e264))
* **ui:** contain mobile work overflow and restore bottom nav ([3fbb446](https://github.com/uniskela/adhd-hub/commit/3fbb446266cb4ed5b6078bfdfcaf2fd90be2053f))
* **ui:** hide closed dialogs by scoping flex to dialog[open] ([a5c20b1](https://github.com/uniskela/adhd-hub/commit/a5c20b1c5078cdeb03f4ba7e96e45c5f7ab18c7b))
* **ui:** keep mobile tab bar viewport-fixed and unclip dialog actions ([32063fd](https://github.com/uniskela/adhd-hub/commit/32063fd8fd0eb01467973a8ec489802bfad36333))
* **ui:** make Notes panel body scroll with absolute layout ([e7b3cc5](https://github.com/uniskela/adhd-hub/commit/e7b3cc50b9bdf3871b5f305adadba32c06efc362))
* **ui:** Notes overlay exclusivity and reliable scroll ([3e6e1a6](https://github.com/uniskela/adhd-hub/commit/3e6e1a6b01a18eeedb74b9b204ee05fff0c20d9a))
* **ui:** use open-up and close icons for Notes disclosure ([fdbfeef](https://github.com/uniskela/adhd-hub/commit/fdbfeef674de7e1e1ff17c2bbf0d774e9d2dff07))
* **ui:** v0.8.1 usability blockers and multi-forge profiles ([dfcd2b2](https://github.com/uniskela/adhd-hub/commit/dfcd2b253bce8788ba3a688585b3026844e72b2d))
* **ui:** v0.8.1 usability blockers and multi-forge profiles ([47cb5d3](https://github.com/uniskela/adhd-hub/commit/47cb5d34295e10e8e7576164a3e04893eb7ca096))
* **wiki:** open external markdown links in new tab and document wiki drift audits ([d5dbbe3](https://github.com/uniskela/adhd-hub/commit/d5dbbe34c2645313d3a2be867bd5b272c4394c62))

## [0.8.0](https://github.com/uniskela/adhd-hub/compare/v0.7.0...v0.8.0) (2026-09-12)


### Features

* **forge:** B2a inbound authority and stop Hub-primary mirroring ([22e1b57](https://github.com/uniskela/adhd-hub/commit/22e1b57c8a693b5ab4647f205349d8fbdce2b6f4))
* **forge:** B2b remote-first mark_done, promote, and reconcile ([865569a](https://github.com/uniskela/adhd-hub/commit/865569aaf547ed71dfdb37f2f76f4724140511f9))
* **forge:** Foundation B2a inbound authority ([#74](https://github.com/uniskela/adhd-hub/issues/74)) ([6894e08](https://github.com/uniskela/adhd-hub/commit/6894e0844c70abdb11b7f4bdb781373e48d17c10))
* **forge:** Foundation B2b remote-first outbound + reconcile ([#80](https://github.com/uniskela/adhd-hub/issues/80)) ([631d998](https://github.com/uniskela/adhd-hub/commit/631d998bc35e71518ca6b6334acdec80381f4962))
* redesign dashboard and documentation ([678c7b6](https://github.com/uniskela/adhd-hub/commit/678c7b6604d79a796b491254fa7c0f5a0aba4075))
* **ui:** redesign dashboard and documentation experience ([2f9e00d](https://github.com/uniskela/adhd-hub/commit/2f9e00d950e0630174c34970ef2af78d73316b00))
* **work:** add source-aware work identity and authority model ([#73](https://github.com/uniskela/adhd-hub/issues/73)) ([4a9db5d](https://github.com/uniskela/adhd-hub/commit/4a9db5d01217389eb3845ba0efba3658a534202b))


### Bug Fixes

* **ui:** restore project dialog cancel action ([892f63e](https://github.com/uniskela/adhd-hub/commit/892f63e952c10dc89ecc5a5f49291eee157039f3))


### Documentation

* add UI and docs redesign design spec ([f0ea1f8](https://github.com/uniskela/adhd-hub/commit/f0ea1f8ececbe23d03d3fe246ba50c95d22a94c8))
* add ui redesign implementation plan ([4a842ec](https://github.com/uniskela/adhd-hub/commit/4a842ec149e7f934e656adf5bd2ea0aee12dc7bb))
* fix connect navigation label and OAuth anchor ([dda703e](https://github.com/uniskela/adhd-hub/commit/dda703e704e2385d58a6f20ed64fa6a26876ec34))
* lock UI redesign interaction decisions ([a338203](https://github.com/uniskela/adhd-hub/commit/a338203e0363abdca4b79de8cb7a92fc426fa97e))
* lock ui redesign palette ([23a5580](https://github.com/uniskela/adhd-hub/commit/23a5580815689d44b52b762a14d2c600524688ff))
* preserve setup guide while updating Settings paths ([cf0ea98](https://github.com/uniskela/adhd-hub/commit/cf0ea984b6428ae436add2f2a9bcfbb74fcf9953))
* refine ui redesign implementation plan ([780be97](https://github.com/uniskela/adhd-hub/commit/780be977b54087589b44ec0117111c57eb383739))

## [0.7.0](https://github.com/uniskela/adhd-hub/compare/v0.6.0...v0.7.0) (2026-09-11)


### Features

* **openclaw:** record protected hook token pairing failures ([25ddab8](https://github.com/uniskela/adhd-hub/commit/25ddab816b44a85cf9f2f0fa0f56d3ab39a5c172))


### Bug Fixes

* align continuity setup and installation docs ([b1e323c](https://github.com/uniskela/adhd-hub/commit/b1e323c2933b1ae86b3537a968c2904e3aac2d1e))
* align Cursor continuity policy ([7b8db50](https://github.com/uniskela/adhd-hub/commit/7b8db50c5e2e36532da00464a88649f473c70fff))
* align packaged Cursor fallback guidance ([b291f62](https://github.com/uniskela/adhd-hub/commit/b291f62c173d9c9f30a1b4938a8f111670b48b3e))
* align repository Cursor rule ([d7fb066](https://github.com/uniskela/adhd-hub/commit/d7fb066d2129ebde15efe463600a6f8ba8380fb7))
* align setup skills and continuity guidance ([b215ed0](https://github.com/uniskela/adhd-hub/commit/b215ed00cf7e9cb1429b906e48f74b69695af8e7))
* **openclaw:** persist secure pairing prompt origin ([6328618](https://github.com/uniskela/adhd-hub/commit/63286188447c68a8d465cf358e81e42f1bf2f5c9))
* **openclaw:** preserve canonical secure prompt across pairing status ([b3dcf3e](https://github.com/uniskela/adhd-hub/commit/b3dcf3e4de68b4a8d8ff2b26bdb9dda937189f42))
* **openclaw:** surface secure token provisioning failures ([c803d86](https://github.com/uniskela/adhd-hub/commit/c803d860058a4affbbd1d469f06569af22599bd9))
* **ui:** explain OpenClaw protected-token pairing failures ([6807ad9](https://github.com/uniskela/adhd-hub/commit/6807ad923bfc210c83d1f986b5020d740875f32e))
* **ui:** explain OpenClaw protected-token pairing failures ([486abbb](https://github.com/uniskela/adhd-hub/commit/486abbb5ae3baf4538106b801ab451902f96b0c2))
* **ui:** remove unrelated clipboard diff ([8dc4756](https://github.com/uniskela/adhd-hub/commit/8dc47566f735e12194702ac9030bcb411c775258))
* **ui:** restore clipboard handler syntax ([a6c8264](https://github.com/uniskela/adhd-hub/commit/a6c82647f8a5a7a80e58241d3d1a2f3cfb906ef1))
* version refreshed continuity guidance ([93dd336](https://github.com/uniskela/adhd-hub/commit/93dd3360aed30a0f2aa6de543446661c755085de))


### Reverts

* prepare OpenClaw pairing UI regression test ([2a9bc78](https://github.com/uniskela/adhd-hub/commit/2a9bc780c1aad89963de2d4412854f092f90e279))


### Documentation

* add environment variable reference ([060ba1d](https://github.com/uniskela/adhd-hub/commit/060ba1d0d48f28e864b118920ebb52d7261a2f6d))
* add install and configuration navigation ([f56f2a9](https://github.com/uniskela/adhd-hub/commit/f56f2a98e76ccf4dd660397d1a9accb5d2cae571))
* add installation guide ([88b161f](https://github.com/uniskela/adhd-hub/commit/88b161f2d33edd1c1bc370bbf5c9b3e64d59057b))
* align project agent guidance with v3 policy ([10f7dac](https://github.com/uniskela/adhd-hub/commit/10f7dac828e805311774a3c9a125983f66ce1a7e))
* align session start and pause workflow ([5d512b1](https://github.com/uniskela/adhd-hub/commit/5d512b1ccbebd72cee3d421d36b0b8544e8c4753))
* complete environment variable reference ([976fb7f](https://github.com/uniskela/adhd-hub/commit/976fb7f2dec7d4f66035da518b7f7e518086f152))
* complete environment variable reference ([1fce248](https://github.com/uniskela/adhd-hub/commit/1fce2488e4f5f0b21672509534b3d9cfd7e94014))
* focus homelab guide on Proxmox and Tailscale ([7d8b678](https://github.com/uniskela/adhd-hub/commit/7d8b678a1448ad2cc4c35f8419114bf79d5c8775))
* **openclaw:** document protected hook token prerequisite ([5619402](https://github.com/uniskela/adhd-hub/commit/56194027d43ece8dad9872cb174ed1165eb2da5c))
* point env example at full reference ([10f718d](https://github.com/uniskela/adhd-hub/commit/10f718dcc3ec7e19103cc0dc94b17fcd3fc4daf9))
* refresh README for 0.6 installation and companions ([f27bf62](https://github.com/uniskela/adhd-hub/commit/f27bf624f0dc0f9b592c038b43c22551286c5464))
* refresh repository continuity guidance ([deef263](https://github.com/uniskela/adhd-hub/commit/deef2638f12e0fe6ba98f63f55b6c6d10606102d))
* surface install and environment guides ([0b14f6f](https://github.com/uniskela/adhd-hub/commit/0b14f6f15ea6a770674eefac5d334ff6b12f9b77))

## [0.6.0](https://github.com/uniskela/adhd-hub/compare/v0.5.0...v0.6.0) (2026-09-11)


### Features

* **companions:** opt-in Hub install for Superpowers, Context7, agent-browser, Serena ([e295d48](https://github.com/uniskela/adhd-hub/commit/e295d48be05fa4503214e68d0dc43efb8a277301))
* **companions:** opt-in install for Superpowers, Context7, agent-browser, Serena ([345299a](https://github.com/uniskela/adhd-hub/commit/345299ae2eee74c5b26133c17390688f6b0b42c6))
* **ui:** settings page nav and theme icon toggles ([7f6b28e](https://github.com/uniskela/adhd-hub/commit/7f6b28ef2085dbc55e038e20d418c56accfb460e))


### Bug Fixes

* **companions:** address Bugbot findings for opt-in installs ([a53e18e](https://github.com/uniskela/adhd-hub/commit/a53e18eab1517bc56489daeea4e6f3767dc4130e))
* **ui:** remove close icons from Settings pages ([8c969c9](https://github.com/uniskela/adhd-hub/commit/8c969c9a98b1d987dc4f6c0d70989ed49a37bd4e))


### Documentation

* list all Hub-installable coding companions in index ([bd9560d](https://github.com/uniskela/adhd-hub/commit/bd9560dae7eb67e6a57a00d4d069360f0f8eacea))

## [0.5.0](https://github.com/uniskela/adhd-hub/compare/v0.4.1...v0.5.0) (2026-09-11)


### Features

* **cli:** add use-hub to retarget preferred Hub host ([9d25fb9](https://github.com/uniskela/adhd-hub/commit/9d25fb96d594e5db39cac8d657248d7b90c20350))
* **cli:** add use-hub to switch preferred Hub host ([b3f6b9d](https://github.com/uniskela/adhd-hub/commit/b3f6b9d90c3e810ec05174b79dcb03682d31fc9d))
* **connect:** probe OAuth well-known in doctor ([f3494d5](https://github.com/uniskela/adhd-hub/commit/f3494d5ebcc645126ebd0c98a7e3d5221d146c66))
* MCP OAuth 2.1 for Auth/Authenticate (discovery + PKCE + DCR) ([ddac6d7](https://github.com/uniskela/adhd-hub/commit/ddac6d7693ae24087f318137ed5269d6e20c2963))
* **oauth:** add authorize, token, and DCR under /api/oauth ([3509569](https://github.com/uniskela/adhd-hub/commit/350956914101cc8f0ec33a86332195cfe49906df))
* **oauth:** add discovery metadata and MCP 401 resource_metadata ([409fe3c](https://github.com/uniskela/adhd-hub/commit/409fe3c58cd097c2ed2bf34d0def06c6fda333b6))
* **oauth:** add OAuthStore and MCP-only bearer acceptance ([d45e5df](https://github.com/uniskela/adhd-hub/commit/d45e5dff77a37505a3fa3c32e7a84d9b8601488b))


### Bug Fixes

* **connect:** always probe Hub OAuth discovery in doctor ([d446ee1](https://github.com/uniskela/adhd-hub/commit/d446ee10ddea77e45c8c5174bfb2194cf5f91173))
* loud first-line when Hub MCP is unavailable ([bc68a64](https://github.com/uniskela/adhd-hub/commit/bc68a645f37552bd72984ea10411c10f4e0d6399))
* **oauth:** clear CodeQL password-hash and return-path alerts ([4680b27](https://github.com/uniskela/adhd-hub/commit/4680b274a6a46e4138280d002a0ef23480631c3c))
* **oauth:** rename MCP token prefix to avoid CodeQL password taint ([f51c078](https://github.com/uniskela/adhd-hub/commit/f51c078532593588ad2a5037080c2375cbd92bf2))
* **oauth:** silence CodeQL false positive on MCP bearer digests ([d0a46ba](https://github.com/uniskela/adhd-hub/commit/d0a46ba9575f4272d5a1b6078a207dd122784bc7))
* require a loud first-line when Hub MCP is unavailable ([0c518f8](https://github.com/uniskela/adhd-hub/commit/0c518f8894dd1eec2ceb01baee383aca20c85067))
* tighten ADHD Hub session continuity guidance ([ca7f261](https://github.com/uniskela/adhd-hub/commit/ca7f2616db6a88f93d5fd37daf93a086ee117513))


### Documentation

* document MCP Auth vs Bearer and add OAuth design/plan ([13845c5](https://github.com/uniskela/adhd-hub/commit/13845c56fb31c99190ecb115337e200cb901decf))

## [0.4.1](https://github.com/uniskela/adhd-hub/compare/v0.4.0...v0.4.1) (2026-09-11)


### Features

* add coding companions and ADHD-friendly connect reports ([65ee358](https://github.com/uniskela/adhd-hub/commit/65ee358dcd10ba0b28f17a055b4502443521ac23))
* coding companions and ADHD-friendly connect reports ([79b58d2](https://github.com/uniskela/adhd-hub/commit/79b58d2ede14793d6863d196be385c8c7747d70f))
* **ui:** list manual companions in Settings with upstream source links ([c12a144](https://github.com/uniskela/adhd-hub/commit/c12a1446807ce903c7c176fd9568e8e7110d59f5))


### Bug Fixes

* tighten AGENTS continuity block and skip trivial Hub calls ([7f40986](https://github.com/uniskela/adhd-hub/commit/7f409862c1e3176763b86bf35aada2eec10f7f6f))
* tighten AGENTS continuity block and skip trivial Hub calls ([4741c97](https://github.com/uniskela/adhd-hub/commit/4741c972f6b61e0e512e4532dbee5372ddd3fecc))


### Documentation

* align README and setup with shipped v0.4.0 ([30f2716](https://github.com/uniskela/adhd-hub/commit/30f2716bced901143050e66f272bb4c2e9fd5c5a))
* align README and setup with v0.4.0 connect pairing ([b280c0a](https://github.com/uniskela/adhd-hub/commit/b280c0af461295f5aa92d2723daed93d11353c7d))
* clarify companion roles and don't recommend installing everything ([d827806](https://github.com/uniskela/adhd-hub/commit/d8278062f255735759040828e859e55df9cdf188))

## [0.4.0](https://github.com/uniskela/adhd-hub/compare/v0.3.11...v0.4.0) (2026-09-10)


### Features

* connect agent prefs, install wheel UX, and OpenClaw pairing ([#40](https://github.com/uniskela/adhd-hub/issues/40)) ([0ac8e6e](https://github.com/uniskela/adhd-hub/commit/0ac8e6e063ad0fc0df829a96d7a3b4d6d167c31b))

## [0.3.11](https://github.com/uniskela/adhd-hub/compare/v0.3.10...v0.3.11) (2026-09-10)


### Features

* safer CLI connect handshake (no server token in shell env) ([#38](https://github.com/uniskela/adhd-hub/issues/38)) ([e665937](https://github.com/uniskela/adhd-hub/commit/e6659378fa48b929de2f939e426561e3ecaf6a04))


### Bug Fixes

* import forge inbox issues with [ADHD] title without hub label ([#37](https://github.com/uniskela/adhd-hub/issues/37)) ([7369c13](https://github.com/uniskela/adhd-hub/commit/7369c1394d437b09520de3faca08a01a0f5f3f57))

## [0.3.10](https://github.com/uniskela/adhd-hub/compare/v0.3.9...v0.3.10) (2026-09-10)


### Features

* versioned scrypt KDF for encrypted backups ([#35](https://github.com/uniskela/adhd-hub/issues/35)) ([45396c2](https://github.com/uniskela/adhd-hub/commit/45396c28d9be87b56ff48293e178d1083d7fcc1e))


### Bug Fixes

* offline-safe Docker start and post-audit runtime follow-ups ([#33](https://github.com/uniskela/adhd-hub/issues/33)) ([a547863](https://github.com/uniskela/adhd-hub/commit/a547863c12868eb1d6003b2867078fe35afd51bb))


### Documentation

* migrate public wiki from Jekyll to Zensical ([#32](https://github.com/uniskela/adhd-hub/issues/32)) ([a7d9af1](https://github.com/uniskela/adhd-hub/commit/a7d9af1bb4e9705a3f0e739b65fb38de2fd3b9ba))

## [0.3.9](https://github.com/uniskela/adhd-hub/compare/v0.3.8...v0.3.9) (2026-09-10)


### Bug Fixes

* **ui:** stop assigning to imported module bindings ([#30](https://github.com/uniskela/adhd-hub/issues/30)) ([0dfcfc7](https://github.com/uniskela/adhd-hub/commit/0dfcfc7454ea3dff4145e84b6244c98fc076163e))

## [0.3.8](https://github.com/uniskela/adhd-hub/compare/v0.3.7...v0.3.8) (2026-09-10)


### Features

* Wave 4 — maintainability, UI modules, and a11y ([#19](https://github.com/uniskela/adhd-hub/issues/19)) ([#28](https://github.com/uniskela/adhd-hub/issues/28)) ([500a1fe](https://github.com/uniskela/adhd-hub/commit/500a1fe54fbb0a91c52afed3e65f082bd4d2e373))

## [0.3.7](https://github.com/uniskela/adhd-hub/compare/v0.3.6...v0.3.7) (2026-09-10)


### Features

* Wave 3 ops — durable sessions, PWA, encrypted backups ([#26](https://github.com/uniskela/adhd-hub/issues/26)) ([679018b](https://github.com/uniskela/adhd-hub/commit/679018beaccf758e6d483b48133b471f5f16cfb9))


### Documentation

* mark Waves 1–2 shipped in 0.3.6; next is Wave 3 ([#25](https://github.com/uniskela/adhd-hub/issues/25)) ([92495b5](https://github.com/uniskela/adhd-hub/commit/92495b5f028c9b425fb2493d92a7295e8c334f87))

## [0.3.6](https://github.com/uniskela/adhd-hub/compare/v0.3.5...v0.3.6) (2026-09-09)


### Features

* Wave 1 ADHD UX — reminders, soft-archive, focus mode ([#22](https://github.com/uniskela/adhd-hub/issues/22)) ([634dbab](https://github.com/uniskela/adhd-hub/commit/634dbab6e3e311383ac4e2386bdca34259a55ba5))
* Wave 2 MCP parity — pause, overview, workspace register ([#24](https://github.com/uniskela/adhd-hub/issues/24)) ([c05308f](https://github.com/uniskela/adhd-hub/commit/c05308f0409f6ad85d945fda13fd96e76d33d589))

## [0.3.5](https://github.com/uniskela/adhd-hub/compare/v0.3.4...v0.3.5) (2026-09-09)


### Features

* forge issue inbox for cloud agents without Hub MCP ([#14](https://github.com/uniskela/adhd-hub/issues/14)) ([a97f7e7](https://github.com/uniskela/adhd-hub/commit/a97f7e755631e25a86c5a5bc546fbfa687814fee))
* Hub connect one-liner + full improvement roadmap ([#13](https://github.com/uniskela/adhd-hub/issues/13)) ([9c71432](https://github.com/uniskela/adhd-hub/commit/9c71432670810730504338f4443576777b594fd8))

## [0.3.4](https://github.com/uniskela/adhd-hub/compare/v0.3.3...v0.3.4) (2026-09-09)


### Features

* add ADHD-friendly project agent setup and workflow improvements ([#12](https://github.com/uniskela/adhd-hub/issues/12)) ([302e51d](https://github.com/uniskela/adhd-hub/commit/302e51d79b75749eded0e512326fbbc2eba2bfea))


### Documentation

* add ADHD-friendly Pages portal ([#10](https://github.com/uniskela/adhd-hub/issues/10)) ([77d43bc](https://github.com/uniskela/adhd-hub/commit/77d43bcb5e091e7ac25d6548120ca07e85fd079c))

## [0.3.3](https://github.com/uniskela/adhd-hub/compare/v0.3.2...v0.3.3) (2026-09-09)


### Bug Fixes

* **auth:** trust configured public origin ([#8](https://github.com/uniskela/adhd-hub/issues/8)) ([e3ade36](https://github.com/uniskela/adhd-hub/commit/e3ade36efc51524f9ffecfcc4d177461acb13d45))

## [0.3.2](https://github.com/uniskela/adhd-hub/compare/v0.3.1...v0.3.2) (2026-09-09)


### Bug Fixes

* harden public release flow and CORS ([#6](https://github.com/uniskela/adhd-hub/issues/6)) ([e4147f1](https://github.com/uniskela/adhd-hub/commit/e4147f1bf7932cd39f73df9c6f130c4e41300e0c))

## [0.3.1](https://github.com/uniskela/adhd-hub/compare/v0.3.0...v0.3.1) (2026-09-09)


### Features

* add UI login, forge import, and instance backup ([22643ee](https://github.com/uniskela/adhd-hub/commit/22643ee22094e47023f2f4e8e44197534038973c))
* release 0.3.0 with focused dashboard, secure login, and rewards ([#4](https://github.com/uniskela/adhd-hub/issues/4)) ([d32e12a](https://github.com/uniskela/adhd-hub/commit/d32e12aa564c1d978a13274d552dbcc4ecaeacc8))
* UI login, forge import, and instance backup (v0.2.0) ([0ef00a7](https://github.com/uniskela/adhd-hub/commit/0ef00a77d442595dce640f1aca10f9f0e1bc1ba8))

## 0.3.0 (2026-09-09)

### Features

- Focused Now, My work, and Progress views with saved pause/resume steps and safe Markdown notes.
- Separate dashboard passwords, HttpOnly browser sessions, token recovery, and login throttling.
- Teal/ivory branding, SVG logo and favicon, light/dark themes, and keyboard-accessible Settings tabs.
- Optional XP, six ranks and milestone badges, and private PNG/text progress sharing with repository attribution.
- GitHub link and running version in Settings; updated MCP setup instructions and assistant skills.

### Fixes

- Prevent duplicate completion rewards and preserve completion dates on retries.
- Protect project selection against stale responses and support browsers with blocked local storage.
- Apply process environment overrides consistently and keep bearer-token clients compatible.

## [0.2.2](https://github.com/uniskela/adhd-hub/compare/v0.2.1...v0.2.2) (2026-09-08)


### Features

* add UI login, forge import, and instance backup ([22643ee](https://github.com/uniskela/adhd-hub/commit/22643ee22094e47023f2f4e8e44197534038973c))
* UI login, forge import, and instance backup (v0.2.0) ([0ef00a7](https://github.com/uniskela/adhd-hub/commit/0ef00a77d442595dce640f1aca10f9f0e1bc1ba8))

## [0.2.1](https://github.com/uniskela/adhd-hub/compare/v0.2.0...v0.2.1) (2026-09-08)


### Features

* add UI login, forge import, and instance backup ([22643ee](https://github.com/uniskela/adhd-hub/commit/22643ee22094e47023f2f4e8e44197534038973c))
* UI login, forge import, and instance backup (v0.2.0) ([0ef00a7](https://github.com/uniskela/adhd-hub/commit/0ef00a77d442595dce640f1aca10f9f0e1bc1ba8))
