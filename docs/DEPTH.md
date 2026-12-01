# 周配菜箱复购入口的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 生鲜周配增长运营员根据生鲜周配会员的续箱曝光请求生成带稳定分桶及熔断原因的续配入口。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 renewal_policy | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/harvestlane/renewal_policy/contracts.py`  `src/harvestlane/renewal_policy/service.py` | `tests/test_renewal_policy.py` |
| M2 renewal_recall | 标题、标记、分面独立召回，按有并列处理的 RRF 合并 | `POST /route-renewal` | `src/harvestlane/renewal_recall/contracts.py` `src/harvestlane/renewal_recall/rank_fusion.py` `src/harvestlane/renewal_recall/service.py` | `tests/test_renewal_recall.py` |
| M3 cohort_routing | 按实验优先级与稳定主体分桶互斥分流，按期限内曝光失败率熔断 | `POST /route-renewal` | `src/harvestlane/cohort_routing/contracts.py` `src/harvestlane/cohort_routing/allocator.py` `src/harvestlane/cohort_routing/service.py` | `tests/test_cohort_routing.py` |
| M4 box_composition | 逐项校验配包件的有效期、总件数、必备项与禁止项 | `POST /route-renewal` | `src/harvestlane/box_composition/contracts.py` `src/harvestlane/box_composition/kit.py` `src/harvestlane/box_composition/service.py` | `tests/test_box_composition.py` |
| M5 checkout_lane | 按组权重使用最大余数法分配位置，可在类别稀缺时回收容量 | `POST /route-renewal` | `src/harvestlane/checkout_lane/contracts.py` `src/harvestlane/checkout_lane/quota.py` `src/harvestlane/checkout_lane/service.py` | `tests/test_checkout_lane.py` |
| M6 exposure_journal | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/harvestlane/exposure_journal/contracts.py`  `src/harvestlane/exposure_journal/service.py` | `tests/test_exposure_journal.py` |
| M7 delivery_schedule | 按配送线路、下单日期和会员条件核算可送日期 | `POST /route-renewal` | `src/harvestlane/delivery_schedule/contracts.py` `src/harvestlane/delivery_schedule/delivery_schedule_rules.py` | `tests/test_delivery_schedule.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/harvestlane/box_composition/service.py` | `tests/test_box_composition.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/harvestlane/renewal_policy/service.py` | `tests/test_renewal_policy.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/harvestlane/renewal_policy/service.py` | `tests/test_renewal_policy.py::TestCatalog::test_commit_and_restart` |
| TRAP-42 | 熔断聚合只读取请求前已落账的曝光结果 | `src/harvestlane/cohort_routing/service.py` | `tests/test_cohort_routing.py::TestSignal::test_circuit_ignores_future_outcomes` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/harvestlane/renewal_recall/service.py` | `tests/test_renewal_recall.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-50 | 通道量纲变更不应改变融合排名 | `src/harvestlane/renewal_recall/service.py` | `tests/test_renewal_recall.py::TestRetrieval::test_fusion_scale_invariance` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/harvestlane/cohort_routing/service.py` | `tests/test_cohort_routing.py::TestSignal::test_candidate_invariance_in_mixed_batch` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/harvestlane/renewal_recall/service.py` | `tests/test_renewal_recall.py::TestRetrieval::test_upstream_dictionary_replacement` |

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
