"""生成 DocQA 评测集 v3：保留 v2 已人工核验的法规子集，补充多文档类型、多题型的合成语料。

运行（ai-python 目录）：
    python scripts/build_corpus_v3.py

产物：src/docqa_ai/eval/corpus_v3.json
- v2 法规题（56 条）保持 human_label=true / human_verified 不变；
- 新增 8 篇不同体裁文档（HR 制度、差旅报销、技术手册、故障复盘、财报、安全基线、
  数据合规指南、入职 SOP）共 190 道机器预标注题（human_label=false /
  machine_prelabeled），标签可由人工逐题抽检后升级；
- 新增文档自带表格块（kind=table）与跨段/跨文档干扰，配合 chunk 策略对比与 RAGAS 报告。
"""

from __future__ import annotations

import json
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parents[1] / "src" / "docqa_ai" / "eval"
V2_PATH = EVAL_DIR / "corpus_v2.json"
V3_PATH = EVAL_DIR / "corpus_v3.json"


def section(key: str, text: str) -> tuple[str, str, str]:
    return (key, text, "section")


def table(key: str, text: str) -> tuple[str, str, str]:
    return (key, text, "table")


# ---------------------------------------------------------------------------
# 合成评测文档：内容为本项目自建（非外部法规），用于覆盖更多体裁与表格。
# ---------------------------------------------------------------------------

BUILD_DOCS: list[dict] = [
    {
        "id": "employee-handbook",
        "prefix": "eh",
        "doc_type": "hr_policy",
        "title": "员工手册（2026 版）",
        "chunks": [
            section("scope", "本手册适用于公司全体正式员工与试用期员工，实习生、劳务派遣人员参照执行。"),
            section(
                "working-hours",
                "公司实行标准工时制：工作时间为 9:00 至 18:00，午休 12:00 至 13:00；"
                "弹性打卡范围为 8:30 至 10:00，每日有效工时 8 小时，每周 40 小时。",
            ),
            section(
                "remote-work",
                "远程办公每月最多 4 个工作日，需提前 1 个工作日在 OA 提交申请并经直属主管批准；"
                "连续远程办公不得超过 3 个工作日。",
            ),
            section(
                "annual-leave",
                "年假标准：入职满 1 年不满 10 年的员工每年 5 天；满 10 年不满 20 年每年 10 天；"
                "满 20 年及以上每年 15 天。年假以自然年计算，未休年假可顺延至次年 3 月 31 日，逾期作废。",
            ),
            section(
                "sick-leave",
                "连续病假 3 天以上须提供二级及以上医院出具的诊断证明；病假工资按基本工资的 80% 计发，"
                "且不低于当地最低工资标准的 80%。",
            ),
            section("personal-leave", "事假按小时申请，全年累计不超过 10 个工作日，事假期间不计发工资。"),
            section(
                "overtime",
                "加班须提前在 OA 提交加班申请。工作日延时加班按 1.5 倍、休息日加班按 2 倍、"
                "法定节假日加班按 3 倍支付加班费或安排调休；调休须在 6 个月内使用。",
            ),
            section(
                "attendance",
                "迟到或早退 30 分钟以内每次扣减当月绩效 0.5 分；月度累计 3 次及以上给予书面警告。"
                "旷工 1 天扣发 3 天工资，连续旷工 3 天视为严重违纪。",
            ),
            section(
                "probation",
                "试用期规定：三年以上固定期限及无固定期限劳动合同试用期不超过 6 个月；"
                "一年以上不满三年不超过 2 个月；三个月以上不满一年不超过 1 个月。"
                "试用期工资不低于转正工资的 80%。",
            ),
            section(
                "approval-limits",
                "费用审批权限：单笔 5,000 元以下由部门负责人审批；5,000 元（含）至 20,000 元由分管副总裁审批；"
                "20,000 元（含）以上由总裁审批。",
            ),
            section(
                "conflict-of-interest",
                "员工及近亲属不得与公司进行未披露的商业交易；收到价值超过 200 元的礼品，"
                "须在 5 个工作日内向合规部申报。",
            ),
            section(
                "leave-approval",
                "请假审批权限：3 天以内由直属主管审批；3 天（含）至 7 天由部门负责人审批；"
                "7 天（含）以上由分管副总裁审批。",
            ),
        ],
        "queries": [
            ("emp-q01", "single_hop", "入职满 1 年不满 10 年的员工年假有几天？", ["annual-leave"], "每年 5 天。"),
            ("emp-q02", "single_hop", "入职满 10 年不满 20 年每年有几天年假？", ["annual-leave"], "每年 10 天。"),
            (
                "emp-q03",
                "single_hop",
                "未休年假最晚可以顺延到什么时候？",
                ["annual-leave"],
                "次年 3 月 31 日，逾期作废。",
            ),
            ("emp-q04", "single_hop", "远程办公每月最多几个工作日？", ["remote-work"], "每月最多 4 个工作日。"),
            ("emp-q05", "single_hop", "申请远程办公需要提前多久在 OA 提交申请？", ["remote-work"], "提前 1 个工作日。"),
            ("emp-q06", "single_hop", "连续远程办公不得超过几个工作日？", ["remote-work"], "不得超过 3 个工作日。"),
            (
                "emp-q07",
                "numerical",
                "公司标准工时制下每日和每周的有效工时是多少？",
                ["working-hours"],
                "每日 8 小时，每周 40 小时。",
            ),
            ("emp-q08", "single_hop", "弹性打卡的时间范围是几点到几点？", ["working-hours"], "8:30 至 10:00。"),
            ("emp-q09", "single_hop", "午休时间是几点到几点？", ["working-hours"], "12:00 至 13:00。"),
            ("emp-q10", "single_hop", "连续病假几天以上需要提供二级及以上医院证明？", ["sick-leave"], "3 天以上。"),
            ("emp-q11", "numerical", "病假工资按基本工资的多少计发？", ["sick-leave"], "按基本工资的 80% 计发。"),
            ("emp-q12", "single_hop", "事假全年累计不超过多少个工作日？", ["personal-leave"], "不超过 10 个工作日。"),
            ("emp-q13", "numerical", "工作日延时加班的加班费倍数是多少？", ["overtime"], "1.5 倍。"),
            ("emp-q14", "numerical", "休息日加班的加班费倍数是多少？", ["overtime"], "2 倍。"),
            ("emp-q15", "numerical", "法定节假日加班的加班费倍数是多少？", ["overtime"], "3 倍。"),
            ("emp-q16", "single_hop", "调休必须在多长时间内使用？", ["overtime"], "6 个月内。"),
            ("emp-q17", "numerical", "迟到或早退 30 分钟以内每次扣减当月绩效多少分？", ["attendance"], "0.5 分。"),
            ("emp-q18", "single_hop", "旷工 1 天扣发几天工资？", ["attendance"], "扣发 3 天工资。"),
            ("emp-q19", "single_hop", "连续旷工多少天视为严重违纪？", ["attendance"], "连续旷工 3 天。"),
            ("emp-q20", "single_hop", "三年以上固定期限劳动合同的试用期上限是多久？", ["probation"], "不超过 6 个月。"),
            ("emp-q21", "single_hop", "一年以上不满三年的劳动合同试用期上限是多久？", ["probation"], "不超过 2 个月。"),
            ("emp-q22", "numerical", "试用期工资不得低于转正工资的多少？", ["probation"], "不低于转正工资的 80%。"),
            ("emp-q23", "single_hop", "单笔 5,000 元以下的费用由谁审批？", ["approval-limits"], "由部门负责人审批。"),
            (
                "emp-q24",
                "single_hop",
                "单笔 5,000 元（含）至 20,000 元由谁审批？",
                ["approval-limits"],
                "由分管副总裁审批。",
            ),
            ("emp-q25", "single_hop", "单笔 20,000 元（含）以上的费用由谁审批？", ["approval-limits"], "由总裁审批。"),
            (
                "emp-q26",
                "numerical",
                "收到价值超过多少元的礼品需要向合规部申报？",
                ["conflict-of-interest"],
                "超过 200 元。",
            ),
            ("emp-q27", "single_hop", "请假 7 天（含）以上由谁审批？", ["leave-approval"], "由分管副总裁审批。"),
            ("emp-q28", "single_hop", "请假 3 天以内由谁审批？", ["leave-approval"], "由直属主管审批。"),
        ],
    },
    {
        "id": "travel-expense-policy",
        "prefix": "tx",
        "doc_type": "finance_policy",
        "title": "差旅与费用报销制度（2026 版）",
        "chunks": [
            section(
                "principles",
                "本制度适用于全体员工因公出差。差旅费用遵循事前审批、据实报销、超标自理的原则；"
                "出差前须在 OA 提交出差申请并获得批准。",
            ),
            section(
                "lodging",
                "住宿标准：一线城市（北京、上海、广州、深圳）每人每晚不超过 600 元；"
                "省会城市及计划单列市每人每晚不超过 450 元；其他城市每人每晚不超过 350 元。",
            ),
            section(
                "air",
                "乘坐飞机原则上为经济舱；单程飞行时间超过 4 小时，或职级为总监及以上的，可乘坐公务舱。"
                "机票须通过公司商旅平台预订。",
            ),
            section(
                "rail",
                "乘坐火车原则上为高铁/动车二等座；夜间乘车超过 6 小时，或总监及以上可乘坐一等座；普通列车标准为硬卧。",
            ),
            section(
                "local-transport",
                "出差期间市内交通优先选择公共交通，单日不超过 100 元凭票报销；22:00 至次日 6:00 期间可乘坐出租车。",
            ),
            section(
                "meals",
                "出差期间餐补为每人每天 120 元，按自然日计算；已享受会议餐或业务招待餐的餐次，不再重复享受餐补。",
            ),
            section(
                "deadline",
                "报销须在出差结束后 15 个工作日内提交；超过 30 天的报销单须由财务总监特批。",
            ),
            section(
                "documents",
                "报销需提供发票原件或电子发票、行程单、出差审批单编号；单张发票金额超过 1,000 元的，须附消费明细。",
            ),
            section(
                "entertainment",
                "业务招待须提前申请：人均不超过 150 元，单次总额不超过 3,000 元；白酒类费用不得报销。",
            ),
            section(
                "advance",
                "出差借款须在归来后 10 个工作日内冲销；逾期未冲销的，从当月工资中扣回。",
            ),
            section(
                "overspend",
                "因客观原因超标的，须在报销单中注明原因并经分管副总裁批准，否则超标部分由个人自理。",
            ),
        ],
        "queries": [
            ("tx-q01", "numerical", "一线城市住宿费每人每晚上限是多少？", ["lodging"], "600 元。"),
            ("tx-q02", "numerical", "省会城市及计划单列市住宿费上限是多少？", ["lodging"], "450 元。"),
            ("tx-q03", "numerical", "其他城市住宿费上限是多少？", ["lodging"], "350 元。"),
            (
                "tx-q04",
                "multi_hop",
                "乘坐飞机公务舱需要满足什么条件？",
                ["air"],
                "单程飞行时间超过 4 小时，或职级为总监及以上。",
            ),
            ("tx-q05", "single_hop", "乘坐高铁/动车原则上是什么座位？", ["rail"], "二等座。"),
            ("tx-q06", "single_hop", "夜间乘车超过 6 小时可以乘坐什么座位？", ["rail"], "可乘坐一等座。"),
            ("tx-q07", "numerical", "出差期间市内交通单日报销上限是多少？", ["local-transport"], "单日不超过 100 元。"),
            ("tx-q08", "single_hop", "出差期间什么时段可以乘坐出租车？", ["local-transport"], "22:00 至次日 6:00。"),
            ("tx-q09", "numerical", "出差餐补标准是每人每天多少元？", ["meals"], "每人每天 120 元。"),
            ("tx-q10", "single_hop", "已享受招待餐的餐次还能重复领取餐补吗？", ["meals"], "不能重复享受。"),
            ("tx-q11", "single_hop", "出差结束后多少个工作日内须提交报销？", ["deadline"], "15 个工作日内。"),
            ("tx-q12", "single_hop", "超过 30 天的报销单由谁特批？", ["deadline"], "财务总监。"),
            ("tx-q13", "single_hop", "单张发票超过多少元须附消费明细？", ["documents"], "超过 1,000 元。"),
            ("tx-q14", "numerical", "业务招待人均标准是多少？", ["entertainment"], "人均不超过 150 元。"),
            ("tx-q15", "numerical", "业务招待单次总额上限是多少？", ["entertainment"], "单次不超过 3,000 元。"),
            ("tx-q16", "single_hop", "业务招待中的白酒费用能否报销？", ["entertainment"], "不得报销。"),
            ("tx-q17", "single_hop", "出差借款须在归来后多少个工作日内冲销？", ["advance"], "10 个工作日内。"),
            ("tx-q18", "single_hop", "出差借款逾期未冲销如何处理？", ["advance"], "从当月工资中扣回。"),
            ("tx-q19", "single_hop", "超标费用因客观原因需要由谁批准？", ["overspend"], "分管副总裁。"),
            ("tx-q20", "single_hop", "出差申请在哪里提交？", ["principles"], "在 OA 提交。"),
            ("tx-q21", "single_hop", "住宿 600 元上限适用于哪些城市？", ["lodging"], "北京、上海、广州、深圳。"),
            ("tx-q22", "single_hop", "机票必须通过什么渠道预订？", ["air"], "公司商旅平台。"),
            (
                "tx-q23",
                "single_hop",
                "报销需要提供哪些凭证？",
                ["documents"],
                "发票原件或电子发票、行程单、出差审批单编号。",
            ),
            ("tx-q24", "single_hop", "乘坐普通列车的标准是什么？", ["rail"], "硬卧。"),
        ],
    },
    {
        "id": "gateway-manual",
        "prefix": "gw",
        "doc_type": "technical_manual",
        "title": "DocQA 网关产品手册 v3.2",
        "chunks": [
            section(
                "architecture",
                "网关基于 Spring Cloud Gateway MVC 实现，负责统一鉴权、限流、路由转发与审计；"
                "下游为 Python 推理服务与 Java 文档服务。",
            ),
            section(
                "ports",
                "网关默认监听 8080 端口，管理端口为 9090；健康检查路径为管理端口下的 /actuator/health，"
                "业务接口统一使用 /api/v1 前缀。",
            ),
            section(
                "rate-limit",
                "默认按租户令牌桶限流 100 QPS，突发容量 200；触发限流返回 HTTP 429，并在响应头携带 Retry-After。",
            ),
            section(
                "timeout",
                "上游默认连接超时 2 秒，读超时 30 秒；文档解析接口单独配置读超时 120 秒。",
            ),
            section(
                "retry",
                "仅对 GET 请求以及 502、503、504 响应重试，最多 2 次，指数退避从 200ms 起步；POST 请求不自动重试。",
            ),
            section(
                "circuit-breaker",
                "连续 20 次失败或错误率超过 50% 时触发熔断，熔断持续 30 秒后进入半开状态探测。",
            ),
            table(
                "error-codes",
                "错误码 | 含义\n40001 | 参数错误\n40101 | 未认证\n40301 | 无权限\n42901 | 触发限流\n50001 | 上游异常\n50401 | 上游超时",
            ),
            section(
                "versioning",
                "路由按 /api/v1 与 /api/v2 并行发布，旧版本在弃用公告 90 天后下线；"
                "灰度流量通过请求头 X-Canary: true 引流 5%。",
            ),
            section(
                "observability",
                "访问日志保留 30 天，审计日志保留 180 天；请求头 X-Request-Id 贯穿全链路，客户端未携带时由网关生成 UUID。",
            ),
            section(
                "deployment",
                "生产环境至少部署 3 个副本，滚动更新使用 maxUnavailable=0、maxSurge=1；就绪探针连续失败 3 次后移除流量。",
            ),
            section(
                "hot-reload",
                "路由配置存放在配置中心，变更后 10 秒内生效，无需重启网关。",
            ),
            section(
                "rollback",
                "发布异常时执行回滚脚本，可在 2 分钟内切回上一稳定版本。",
            ),
        ],
        "queries": [
            ("gw-q01", "single_hop", "网关基于什么框架实现？", ["architecture"], "Spring Cloud Gateway MVC。"),
            ("gw-q02", "single_hop", "网关默认监听哪个端口？", ["ports"], "8080 端口。"),
            ("gw-q03", "single_hop", "网关管理端口是多少？", ["ports"], "9090。"),
            ("gw-q04", "single_hop", "健康检查路径是什么？", ["ports"], "管理端口下的 /actuator/health。"),
            ("gw-q05", "single_hop", "业务接口统一前缀是什么？", ["ports"], "/api/v1。"),
            ("gw-q06", "numerical", "默认按租户限流的 QPS 和突发容量是多少？", ["rate-limit"], "100 QPS，突发 200。"),
            (
                "gw-q07",
                "single_hop",
                "触发限流返回什么 HTTP 状态码？",
                ["rate-limit"],
                "HTTP 429，并携带 Retry-After 响应头。",
            ),
            ("gw-q08", "numerical", "上游默认连接超时是多少？", ["timeout"], "2 秒。"),
            ("gw-q09", "numerical", "上游默认读超时是多少？", ["timeout"], "30 秒。"),
            ("gw-q10", "numerical", "文档解析接口的读超时是多少？", ["timeout"], "120 秒。"),
            ("gw-q11", "multi_hop", "哪些请求会被网关自动重试？", ["retry"], "仅 GET 请求且响应为 502、503、504 时。"),
            ("gw-q12", "numerical", "网关重试最多几次？", ["retry"], "最多 2 次。"),
            ("gw-q13", "numerical", "重试的指数退避从多少毫秒起步？", ["retry"], "从 200ms 起步。"),
            ("gw-q14", "single_hop", "POST 请求会自动重试吗？", ["retry"], "不会自动重试。"),
            ("gw-q15", "multi_hop", "什么条件下会触发熔断？", ["circuit-breaker"], "连续 20 次失败或错误率超过 50%。"),
            ("gw-q16", "numerical", "熔断持续多长时间？", ["circuit-breaker"], "30 秒。"),
            ("gw-q17", "table_lookup", "错误码 42901 表示什么？", ["error-codes"], "触发限流。"),
            ("gw-q18", "table_lookup", "错误码 50401 表示什么？", ["error-codes"], "上游超时。"),
            ("gw-q19", "table_lookup", "错误码 40101 表示什么？", ["error-codes"], "未认证。"),
            ("gw-q20", "single_hop", "旧版本 API 在弃用公告后多久下线？", ["versioning"], "90 天后下线。"),
            (
                "gw-q21",
                "single_hop",
                "灰度流量通过哪个请求头引流，比例是多少？",
                ["versioning"],
                "X-Canary: true，引流 5%。",
            ),
            ("gw-q22", "single_hop", "访问日志保留多少天？", ["observability"], "30 天。"),
            ("gw-q23", "single_hop", "审计日志保留多少天？", ["observability"], "180 天。"),
            ("gw-q24", "single_hop", "客户端未携带 X-Request-Id 时由谁生成？", ["observability"], "由网关生成 UUID。"),
            ("gw-q25", "multi_hop", "生产环境滚动更新策略是什么？", ["deployment"], "maxUnavailable=0、maxSurge=1。"),
            ("gw-q26", "numerical", "路由配置变更后多久生效？", ["hot-reload"], "10 秒内生效。"),
            ("gw-q27", "numerical", "异常时回滚脚本可以在多长时间内切回上一版本？", ["rollback"], "2 分钟内。"),
            ("gw-q28", "single_hop", "生产环境至少部署多少个网关副本？", ["deployment"], "至少 3 个副本。"),
        ],
    },
    {
        "id": "payment-incident",
        "prefix": "pi",
        "doc_type": "incident_report",
        "title": "2026-11-08 支付回调超时故障复盘报告",
        "chunks": [
            section(
                "summary",
                "2026 年 11 月 8 日 14:05 至 14:47，支付回调服务出现超时故障，影响 12,300 笔回调，"
                "其中 860 笔延迟超过 5 分钟；未造成资金损失。",
            ),
            section(
                "timeline",
                "14:02 发布 v2.31.0；14:05 监控告警回调 P99 超过 8 秒；14:18 定位数据库连接池耗尽；"
                "14:32 执行回滚；14:47 指标恢复正常。",
            ),
            section(
                "root-cause",
                "根因是新版本将数据库连接池最大连接数从 50 调整为 20，同时新增回调重试线程池（32 线程），"
                "高并发下连接等待队列堆积。",
            ),
            section(
                "direct-cause",
                "重试线程池与业务线程共用同一个数据库连接池，未做资源隔离。",
            ),
            section(
                "impact",
                "影响范围为支付回调延迟与前端订单状态更新滞后；退款与对账任务未受影响。",
            ),
            section(
                "mitigation",
                "处置措施：回滚至 v2.30.4；临时将连接池调回 50；对延迟回调按幂等键补发。",
            ),
            section(
                "short-term",
                "短期改进：增加连接池使用率超过 80% 的告警；回调线程池使用独立连接池；"
                "发布前压测必须覆盖回调峰值的 1.5 倍。",
            ),
            section(
                "long-term",
                "长期改进：建立容量评审机制，核心参数变更需 SRE 审批；每季度开展一次故障演练。",
            ),
            section(
                "ownership",
                "复盘会议于 2026-11-10 召开，责任团队为后端组；跟踪 Issue 为 PAY-2048，截止日期为 2026-12-15。",
            ),
            section(
                "lessons",
                "经验教训：不要在同一发布中同时调整连接池与新增线程池；变更单必须附容量评估。",
            ),
        ],
        "queries": [
            ("pi-q01", "single_hop", "本次故障发生在什么时间段？", ["summary"], "2026 年 11 月 8 日 14:05 至 14:47。"),
            ("pi-q02", "numerical", "本次故障影响了多少笔回调？", ["summary"], "12,300 笔。"),
            ("pi-q03", "numerical", "有多少笔回调延迟超过 5 分钟？", ["summary"], "860 笔。"),
            ("pi-q04", "single_hop", "本次故障是否造成资金损失？", ["summary"], "未造成资金损失。"),
            ("pi-q05", "single_hop", "故障是由哪个版本发布引发的？", ["timeline"], "v2.31.0。"),
            ("pi-q06", "single_hop", "最终回滚到了哪个版本？", ["mitigation"], "v2.30.4。"),
            (
                "pi-q07",
                "numerical",
                "新版本把数据库连接池最大连接数从多少改成了多少？",
                ["root-cause"],
                "从 50 调整为 20。",
            ),
            ("pi-q08", "numerical", "新增的回调重试线程池有多少线程？", ["root-cause"], "32 线程。"),
            (
                "pi-q09",
                "multi_hop",
                "本次故障的根因是什么？",
                ["root-cause"],
                "连接池最大连接数从 50 改为 20，同时新增 32 线程重试线程池，高并发下连接等待队列堆积。",
            ),
            (
                "pi-q10",
                "single_hop",
                "回调线程池是否使用了独立连接池？",
                ["direct-cause"],
                "没有，与业务线程共用同一连接池。",
            ),
            ("pi-q11", "single_hop", "哪些业务受到本次故障影响？", ["impact"], "支付回调延迟、前端订单状态更新滞后。"),
            ("pi-q12", "single_hop", "退款与对账任务是否受影响？", ["impact"], "未受影响。"),
            (
                "pi-q13",
                "multi_hop",
                "故障处置时采取了哪些临时措施？",
                ["mitigation"],
                "回滚至 v2.30.4、将连接池调回 50、按幂等键补发延迟回调。",
            ),
            (
                "pi-q14",
                "single_hop",
                "短期改进中新增了什么使用率告警？",
                ["short-term"],
                "连接池使用率超过 80% 的告警。",
            ),
            ("pi-q15", "numerical", "发布前压测必须覆盖回调峰值的多少倍？", ["short-term"], "1.5 倍。"),
            ("pi-q16", "single_hop", "核心参数变更需要哪个团队审批？", ["long-term"], "SRE 审批。"),
            ("pi-q17", "single_hop", "故障演练的频率是多少？", ["long-term"], "每季度一次。"),
            ("pi-q18", "single_hop", "复盘会议在哪一天召开？", ["ownership"], "2026-11-10。"),
            ("pi-q19", "single_hop", "本次故障跟踪的 Issue 编号是什么？", ["ownership"], "PAY-2048。"),
            ("pi-q20", "single_hop", "PAY-2048 的截止日期是哪天？", ["ownership"], "2026-12-15。"),
            (
                "pi-q21",
                "multi_hop",
                "本次复盘总结的主要经验教训是什么？",
                ["lessons"],
                "不要在同一发布中同时调整连接池与新增线程池；变更单必须附容量评估。",
            ),
            ("pi-q22", "single_hop", "变更单必须附带什么？", ["lessons"], "容量评估。"),
        ],
    },
    {
        "id": "annual-report-2025",
        "prefix": "ar",
        "doc_type": "financial_report",
        "title": "星河科技 2025 年度财务报告（节选）",
        "chunks": [
            section(
                "revenue",
                "2025 年度公司实现营业收入 18.6 亿元，同比增长 22.4%；其中云服务收入 11.2 亿元，占营业收入的 60.2%。",
            ),
            section(
                "profit",
                "2025 年归属于母公司股东的净利润为 2.34 亿元，同比增长 18.7%；毛利率为 61.5%，较上年提升 2.1 个百分点。",
            ),
            section(
                "expenses",
                "研发费用 4.12 亿元，同比增长 31.5%，占营业收入的 22.2%；销售费用 2.05 亿元，管理费用 1.18 亿元。",
            ),
            section(
                "cash-flow",
                "经营活动产生的现金流量净额为 3.05 亿元，同比增长 12.0%；期末现金及现金等价物余额 7.8 亿元。",
            ),
            section(
                "balance-sheet",
                "报告期末总资产 32.4 亿元，总负债 11.7 亿元，资产负债率为 36.1%。",
            ),
            table(
                "quarterly-revenue",
                "季度 | 营业收入（亿元）\nQ1 | 3.8\nQ2 | 4.3\nQ3 | 4.9\nQ4 | 5.6\n合计 | 18.6",
            ),
            table(
                "quarterly-profit",
                "季度 | 归母净利润（亿元）\nQ1 | 0.42\nQ2 | 0.51\nQ3 | 0.63\nQ4 | 0.78\n合计 | 2.34",
            ),
            section(
                "customers",
                "付费企业客户 12,800 家，同比增长 26.7%；净收入留存率（NRR）为 118%；年客单价（ARPU）为 8.75 万元。",
            ),
            section(
                "rd",
                "研发人员 1,260 人，占总员工人数的 48%；全年新增发明专利 37 项，累计拥有发明专利 142 项。",
            ),
            section(
                "risks",
                "前五大客户收入占比为 31%，存在客户集中风险；海外收入占比 9%，汇率波动可能对利润产生影响。",
            ),
            section(
                "segments",
                "分业务看，云服务毛利率为 68.0%，行业解决方案毛利率为 46.5%。",
            ),
            section(
                "outlook",
                "公司预计 2026 年营业收入增长 18% 至 23%，研发费用率维持在 20% 至 24% 之间。",
            ),
        ],
        "queries": [
            ("ar-q01", "numerical", "2025 年度营业收入是多少？", ["revenue"], "18.6 亿元。"),
            ("ar-q02", "numerical", "2025 年营业收入同比增长多少？", ["revenue"], "22.4%。"),
            ("ar-q03", "numerical", "2025 年云服务收入是多少？", ["revenue"], "11.2 亿元。"),
            ("ar-q04", "numerical", "云服务收入占营业收入的比重是多少？", ["revenue"], "60.2%。"),
            ("ar-q05", "numerical", "2025 年归母净利润是多少？", ["profit"], "2.34 亿元。"),
            ("ar-q06", "numerical", "归母净利润同比增长多少？", ["profit"], "18.7%。"),
            ("ar-q07", "numerical", "2025 年毛利率是多少，较上年提升多少？", ["profit"], "61.5%，提升 2.1 个百分点。"),
            ("ar-q08", "numerical", "2025 年研发费用是多少？", ["expenses"], "4.12 亿元。"),
            ("ar-q09", "numerical", "研发费用同比增长多少？", ["expenses"], "31.5%。"),
            ("ar-q10", "numerical", "研发费用占营业收入的比重是多少？", ["expenses"], "22.2%。"),
            ("ar-q11", "numerical", "2025 年销售费用是多少？", ["expenses"], "2.05 亿元。"),
            ("ar-q12", "numerical", "2025 年管理费用是多少？", ["expenses"], "1.18 亿元。"),
            ("ar-q13", "numerical", "经营活动现金流量净额是多少？", ["cash-flow"], "3.05 亿元。"),
            ("ar-q14", "numerical", "期末现金及现金等价物余额是多少？", ["cash-flow"], "7.8 亿元。"),
            (
                "ar-q15",
                "multi_hop",
                "报告期末总资产、总负债和资产负债率分别是多少？",
                ["balance-sheet"],
                "总资产 32.4 亿元，总负债 11.7 亿元，资产负债率 36.1%。",
            ),
            ("ar-q16", "table_lookup", "2025 年第三季度营业收入是多少？", ["quarterly-revenue"], "4.9 亿元。"),
            ("ar-q17", "table_lookup", "2025 年第四季度归母净利润是多少？", ["quarterly-profit"], "0.78 亿元。"),
            ("ar-q18", "table_lookup", "2025 年第二季度营业收入是多少？", ["quarterly-revenue"], "4.3 亿元。"),
            ("ar-q19", "numerical", "付费企业客户有多少家？", ["customers"], "12,800 家。"),
            ("ar-q20", "numerical", "付费企业客户同比增长多少？", ["customers"], "26.7%。"),
            ("ar-q21", "numerical", "2025 年净收入留存率 NRR 是多少？", ["customers"], "118%。"),
            ("ar-q22", "numerical", "2025 年年客单价 ARPU 是多少？", ["customers"], "8.75 万元。"),
            ("ar-q23", "multi_hop", "研发人员有多少人，占总员工比例是多少？", ["rd"], "1,260 人，占 48%。"),
            ("ar-q24", "numerical", "公司累计拥有发明专利多少项？", ["rd"], "142 项。"),
            ("ar-q25", "numerical", "前五大客户收入占比是多少？", ["risks"], "31%。"),
            ("ar-q26", "numerical", "海外收入占比是多少？", ["risks"], "9%。"),
            ("ar-q27", "numerical", "云服务毛利率是多少？", ["segments"], "68.0%。"),
            (
                "ar-q28",
                "multi_hop",
                "公司对 2026 年营业收入增长和研发费用率的指引是什么？",
                ["outlook"],
                "营收增长 18% 至 23%，研发费用率维持 20% 至 24%。",
            ),
        ],
    },
    {
        "id": "security-baseline",
        "prefix": "sb",
        "doc_type": "security_baseline",
        "title": "信息安全基线规范 v2.0",
        "chunks": [
            section(
                "password",
                "内部系统密码长度至少 12 位，须包含大小写字母、数字、特殊字符中的至少三类；每 90 天更换一次，且不得与最近 5 次使用过的密码重复。",
            ),
            section(
                "mfa",
                "所有生产环境管理后台与 VPN 必须启用多因素认证；远程访问生产数据库必须经过堡垒机并开启会话录制。",
            ),
            section(
                "permissions",
                "权限管理遵循最小权限与职责分离原则；权限申请需直属主管与资源所有者双审批；离职员工账号须在离职当日 18:00 前禁用。",
            ),
            section(
                "logging",
                "安全审计日志须集中存储不少于 180 天并防篡改；特权操作日志保留 1 年。",
            ),
            section(
                "vulnerability",
                "漏洞修复时限：高危漏洞 7 天内修复，中危漏洞 30 天内修复，低危漏洞 90 天内修复；超期须走风险接受审批。",
            ),
            section(
                "patching",
                "生产服务器操作系统补丁在每月第一个周末的维护窗口更新；紧急补丁须在 24 小时内完成评估、72 小时内完成修复。",
            ),
            section(
                "data-classification",
                "数据分为公开、内部、秘密、机密四个级别；机密数据禁止存放在个人网盘或未加密的移动介质中。",
            ),
            section(
                "encryption",
                "传输层须使用 TLS 1.2 及以上版本；存储的敏感数据使用 AES-256 加密；密钥每 12 个月轮换一次。",
            ),
            section(
                "vendors",
                "第三方供应商接入前须完成安全评估；合同须包含数据保护条款与审计权；每年复评一次。",
            ),
            section(
                "incident-reporting",
                "安全事件须在发现后 1 小时内上报安全团队；重大事件须在 4 小时内报告监管机构（如适用）。",
            ),
        ],
        "queries": [
            ("sb-q01", "numerical", "内部系统密码的最小长度是多少？", ["password"], "至少 12 位。"),
            ("sb-q02", "single_hop", "内部系统密码多久更换一次？", ["password"], "每 90 天更换一次。"),
            ("sb-q03", "numerical", "新密码不得与最近多少次使用过的密码重复？", ["password"], "最近 5 次。"),
            ("sb-q04", "single_hop", "哪些系统必须启用多因素认证？", ["mfa"], "所有生产环境管理后台与 VPN。"),
            ("sb-q05", "multi_hop", "远程访问生产数据库有哪些安全要求？", ["mfa"], "必须经过堡垒机并开启会话录制。"),
            ("sb-q06", "single_hop", "权限申请需要谁审批？", ["permissions"], "直属主管与资源所有者双审批。"),
            ("sb-q07", "single_hop", "离职员工账号最晚什么时候禁用？", ["permissions"], "离职当日 18:00 前。"),
            ("sb-q08", "single_hop", "安全审计日志集中存储不少于多少天？", ["logging"], "不少于 180 天。"),
            ("sb-q09", "single_hop", "特权操作日志保留多久？", ["logging"], "1 年。"),
            ("sb-q10", "single_hop", "高危漏洞必须在多少天内修复？", ["vulnerability"], "7 天内。"),
            ("sb-q11", "single_hop", "中危漏洞必须在多少天内修复？", ["vulnerability"], "30 天内。"),
            ("sb-q12", "single_hop", "低危漏洞必须在多少天内修复？", ["vulnerability"], "90 天内。"),
            (
                "sb-q13",
                "single_hop",
                "生产服务器操作系统补丁在什么时间窗口更新？",
                ["patching"],
                "每月第一个周末的维护窗口。",
            ),
            (
                "sb-q14",
                "multi_hop",
                "紧急补丁的评估和修复时限分别是多久？",
                ["patching"],
                "24 小时内评估，72 小时内修复。",
            ),
            ("sb-q15", "single_hop", "数据分为几个级别？", ["data-classification"], "公开、内部、秘密、机密四个级别。"),
            (
                "sb-q16",
                "multi_hop",
                "机密数据禁止存放在哪些地方？",
                ["data-classification"],
                "个人网盘与未加密的移动介质。",
            ),
            ("sb-q17", "single_hop", "传输层最低可以使用哪个 TLS 版本？", ["encryption"], "TLS 1.2 及以上。"),
            ("sb-q18", "single_hop", "存储敏感数据使用什么加密算法？", ["encryption"], "AES-256。"),
            ("sb-q19", "single_hop", "加密密钥多久轮换一次？", ["encryption"], "每 12 个月轮换一次。"),
            ("sb-q20", "single_hop", "第三方供应商多久复评一次？", ["vendors"], "每年复评一次。"),
            ("sb-q21", "single_hop", "安全事件须在发现后多久上报安全团队？", ["incident-reporting"], "1 小时内。"),
            ("sb-q22", "single_hop", "重大安全事件多久内报告监管机构？", ["incident-reporting"], "4 小时内。"),
        ],
    },
    {
        "id": "privacy-compliance",
        "prefix": "pc",
        "doc_type": "compliance_guide",
        "title": "数据合规与隐私保护指南",
        "chunks": [
            section(
                "scope",
                "本指南适用于公司收集、存储、使用、共享、删除个人信息与业务数据的全部活动，覆盖中国境内业务以及跨境传输场景。",
            ),
            section(
                "legal-basis",
                "处理个人信息应具备同意、履行合同所必需、履行法定义务、公共利益等合法性基础之一；处理敏感个人信息须取得单独同意并说明必要性。",
            ),
            section(
                "minimal",
                "收集个人信息应遵循最小必要原则，不得收集与业务无关的信息；App 不得因用户拒绝非必要权限而拒绝提供基本服务。",
            ),
            section(
                "retention",
                "个人信息保存期限为实现处理目的所必要的最短时间；订单信息自交易完成之日起保存 3 年；账号注销后 15 个工作日内删除或匿名化。",
            ),
            section(
                "cross-border",
                "向境外提供个人信息须开展安全评估或签订标准合同并备案；处理不足 10 万人个人信息的可订立标准合同；重要数据出境一律须申报安全评估。",
            ),
            section(
                "breach",
                "发生或可能发生个人信息泄露、篡改、丢失的，应立即启动应急响应，并在 24 小时内向监管部门报告，同时通知受影响个人。",
            ),
            section(
                "entrust",
                "委托第三方处理个人信息须签订数据处理协议，明确处理目的、期限、方式、信息种类与安全措施；受托方不得转委托。",
            ),
            section(
                "rights",
                "个人有权查阅、复制、更正、补充、删除其个人信息；公司应在收到请求后 15 个工作日内答复。",
            ),
            section(
                "privacy-policy",
                "隐私政策须使用清晰易懂的语言；涉及处理目的、方式、信息种类变化的，应重新取得同意；隐私政策每年至少复核一次。",
            ),
            section(
                "training-audit",
                "全体员工每年至少参加 1 次数据合规培训；合规部每半年开展一次数据安全审计，并形成整改清单。",
            ),
        ],
        "queries": [
            (
                "pc-q01",
                "single_hop",
                "本指南覆盖哪些数据处理活动？",
                ["scope"],
                "收集、存储、使用、共享、删除个人信息与业务数据。",
            ),
            (
                "pc-q02",
                "single_hop",
                "处理敏感个人信息需要满足什么要求？",
                ["legal-basis"],
                "取得单独同意并说明必要性。",
            ),
            ("pc-q03", "single_hop", "App 能否因用户拒绝非必要权限而拒绝提供基本服务？", ["minimal"], "不得拒绝。"),
            ("pc-q04", "single_hop", "订单信息自交易完成起保存多久？", ["retention"], "保存 3 年。"),
            ("pc-q05", "single_hop", "账号注销后多久删除或匿名化个人信息？", ["retention"], "15 个工作日内。"),
            (
                "pc-q06",
                "multi_hop",
                "处理不足 10 万人个人信息出境可以采用什么方式？",
                ["cross-border"],
                "可订立标准合同并备案。",
            ),
            ("pc-q07", "single_hop", "重要数据出境必须做什么？", ["cross-border"], "一律须申报安全评估。"),
            ("pc-q08", "single_hop", "发生个人信息泄露后多久向监管部门报告？", ["breach"], "24 小时内。"),
            ("pc-q09", "single_hop", "数据泄露后是否需要通知受影响个人？", ["breach"], "需要同时通知受影响个人。"),
            (
                "pc-q10",
                "multi_hop",
                "委托第三方处理个人信息的数据处理协议应明确哪些内容？",
                ["entrust"],
                "处理目的、期限、方式、信息种类与安全措施。",
            ),
            ("pc-q11", "single_hop", "受托方可以把处理工作转委托给他人吗？", ["entrust"], "不得转委托。"),
            ("pc-q12", "single_hop", "个人行使查阅、复制等权利时公司多久内答复？", ["rights"], "15 个工作日内。"),
            (
                "pc-q13",
                "multi_hop",
                "隐私政策在什么情况下需要重新取得同意？",
                ["privacy-policy"],
                "处理目的、方式、信息种类发生变化时。",
            ),
            ("pc-q14", "single_hop", "隐私政策至少多久复核一次？", ["privacy-policy"], "每年至少复核一次。"),
            ("pc-q15", "single_hop", "员工每年至少参加几次数据合规培训？", ["training-audit"], "每年至少 1 次。"),
            ("pc-q16", "single_hop", "合规部多久开展一次数据安全审计？", ["training-audit"], "每半年一次。"),
            (
                "pc-q17",
                "multi_hop",
                "处理个人信息的合法性基础包括哪些？",
                ["legal-basis"],
                "同意、履行合同所必需、履行法定义务、公共利益等。",
            ),
            (
                "pc-q18",
                "multi_hop",
                "本指南是否覆盖数据跨境传输场景？",
                ["scope"],
                "覆盖，适用于中国境内业务以及跨境传输场景。",
            ),
            ("pc-q19", "single_hop", "数据安全审计后需要形成什么？", ["training-audit"], "整改清单。"),
            (
                "pc-q20",
                "single_hop",
                "个人信息保存期限的原则是什么？",
                ["retention"],
                "为实现处理目的所必要的最短时间。",
            ),
            ("pc-q21", "single_hop", "收集个人信息应遵循什么原则？", ["minimal"], "最小必要原则。"),
            (
                "pc-q22",
                "single_hop",
                "个人信息泄露应急响应应在什么时候启动？",
                ["breach"],
                "发生或可能发生泄露、篡改、丢失时应立即启动。",
            ),
        ],
    },
    {
        "id": "onboarding-runbook",
        "prefix": "ob",
        "doc_type": "runbook",
        "title": "新员工入职与账号开通 SOP",
        "chunks": [
            section(
                "overview",
                "入职流程分为五步：HR 建档、签订合同、IT 开通账号、部门导师分配、入职培训；全流程原则上在 3 个工作日内完成。",
            ),
            section(
                "materials",
                "新员工须在报到当天提交身份证复印件、学历学位证书、离职证明、银行卡信息以及一寸照片 2 张。",
            ),
            section(
                "accounts",
                "账号在收到 HR 入职通知后 1 个工作日内开通；默认开通邮箱、OA 与代码仓库只读权限；生产权限需单独申请。",
            ),
            section(
                "devices",
                "研发岗位默认配备 16GB 内存、512GB 硬盘的笔记本电脑；行政与销售岗位配备轻薄本；设备领用须在资产系统登记。",
            ),
            section(
                "training",
                "新员工须在入职首月完成 8 门必修课（含信息安全、数据合规），考核 80 分及以上为通过；未通过者须在 5 个工作日内补考。",
            ),
            section(
                "mentor",
                "每位新员工指定 1 名导师，导师每月至少进行 1 次一对一沟通；试用期评估分别在第 30 天、第 60 天、第 90 天进行。",
            ),
            section(
                "badge",
                "工牌在报到当天办理；门禁权限按工位所在楼层开通，访客区域默认不开通。",
            ),
            section(
                "regularization",
                "试用期转正申请须在试用期结束前 10 个工作日提交，经导师、直属主管、HR 三方评估通过后生效。",
            ),
        ],
        "queries": [
            ("ob-q01", "numerical", "入职全流程原则上在几个工作日内完成？", ["overview"], "3 个工作日内。"),
            (
                "ob-q02",
                "single_hop",
                "入职流程分为哪五步？",
                ["overview"],
                "HR 建档、签订合同、IT 开通账号、部门导师分配、入职培训。",
            ),
            (
                "ob-q03",
                "single_hop",
                "新员工报到当天需要提交哪些材料？",
                ["materials"],
                "身份证复印件、学历学位证书、离职证明、银行卡信息、一寸照片 2 张。",
            ),
            ("ob-q04", "single_hop", "账号在收到 HR 通知后多久内开通？", ["accounts"], "1 个工作日内。"),
            ("ob-q05", "single_hop", "新员工默认开通哪些系统权限？", ["accounts"], "邮箱、OA、代码仓库只读权限。"),
            ("ob-q06", "single_hop", "生产权限如何获得？", ["accounts"], "需单独申请。"),
            ("ob-q07", "multi_hop", "研发岗位默认配备什么配置的笔记本电脑？", ["devices"], "16GB 内存、512GB 硬盘。"),
            ("ob-q08", "single_hop", "设备领用需要在哪个系统登记？", ["devices"], "资产系统。"),
            ("ob-q09", "numerical", "新员工入职首月须完成多少门必修课？", ["training"], "8 门。"),
            ("ob-q10", "numerical", "入职培训考核多少分及以上为通过？", ["training"], "80 分。"),
            ("ob-q11", "single_hop", "培训未通过须在多久内补考？", ["training"], "5 个工作日内。"),
            ("ob-q12", "single_hop", "导师每月至少进行几次一对一沟通？", ["mentor"], "每月至少 1 次。"),
            ("ob-q13", "multi_hop", "试用期评估分别在哪些时间点进行？", ["mentor"], "第 30 天、第 60 天、第 90 天。"),
            ("ob-q14", "single_hop", "工牌什么时候办理？", ["badge"], "报到当天。"),
            ("ob-q15", "single_hop", "转正申请须在试用期结束前多久提交？", ["regularization"], "10 个工作日。"),
            ("ob-q16", "single_hop", "转正需要哪三方评估通过？", ["regularization"], "导师、直属主管、HR。"),
        ],
    },
]

NEW_NEGATIVES: list[tuple[str, str, str]] = [
    ("neg-v3-01", "公司是否提供育儿假？", "新增语料未收录育儿假相关条款"),
    ("neg-v3-02", "员工每年有多少天带薪病假？", "语料仅规定病假证明与病假工资，未规定带薪病假天数"),
    ("neg-v3-03", "2025 年公司分红方案是什么？", "财报节选未披露利润分配或分红方案"),
    ("neg-v3-04", "网关支持 QUIC 协议吗？", "手册未提及 QUIC 协议"),
    ("neg-v3-05", "本次故障中 SRE 是谁？", "复盘报告未记录个人姓名"),
    ("neg-v3-06", "公司股票代码是多少？", "财报节选未包含股票代码"),
    ("neg-v3-07", "华为的差旅住宿标准是多少？", "语料仅包含本公司制度，未包含其他公司标准"),
    ("neg-v3-08", "新员工试用期工资是多少？", "入职 SOP 未规定试用期工资"),
    ("neg-v3-09", "公司有多少个海外数据中心？", "语料未提及海外数据中心数量"),
    ("neg-v3-10", "差旅制度对国际出差有什么补贴？", "制度仅规定境内出差标准，未涉及国际出差"),
    ("neg-v3-11", "安全基线要求使用哪种硬件密钥？", "语料未要求特定硬件密钥型号"),
    ("neg-v3-12", "员工可以远程办公到哪个国家？", "制度未规定境外远程办公地点"),
]


def build() -> dict:
    v2 = json.loads(V2_PATH.read_text(encoding="utf-8"))
    documents: list[dict] = list(v2["documents"])
    queries: list[dict] = list(v2["queries"])
    negatives: list[dict] = list(v2["negative_queries"])

    for spec in BUILD_DOCS:
        chunk_ids: dict[str, str] = {}
        chunks: list[dict] = []
        for index, (key, text, kind) in enumerate(spec["chunks"]):
            chunk_id = f"{spec['prefix']}-{index + 1:02d}"
            chunk_ids[key] = chunk_id
            chunk: dict = {
                "chunk_id": chunk_id,
                "chunk_index": index,
                "kind": kind,
                "text": text,
            }
            if kind == "table":
                chunk["is_table"] = True
            chunks.append(chunk)
        documents.append(
            {
                "document_id": spec["id"],
                "title": spec["title"],
                "doc_type": spec["doc_type"],
                "chunks": chunks,
            }
        )
        for qid, qtype, question, keys, gold in spec["queries"]:
            queries.append(
                {
                    "query_id": qid,
                    "question": question,
                    "question_type": qtype,
                    "relevant": [chunk_ids[k] for k in keys],
                    "gold_answer": gold,
                    "allowed_evidence": [chunk_ids[k] for k in keys],
                    "unanswerable": False,
                    "source": [spec["title"]],
                    "human_label": False,
                    "label_status": "machine_prelabeled",
                }
            )
    for qid, question, reason in NEW_NEGATIVES:
        negatives.append(
            {
                "query_id": qid,
                "question": question,
                "question_type": "unanswerable",
                "unanswerable": True,
                "reason": reason,
                "human_label": False,
                "label_status": "machine_prelabeled",
            }
        )

    return {
        "version": "3.0",
        "name": "DocQA 多文档类型评测集 v3（法规 + 8 类业务/技术文档）",
        "created_at": "2026-12-17",
        "scope": "v2 已核验法规题（56 条） + 8 篇自建文档：员工手册、差旅报销制度、网关产品手册、"
        "支付回调故障复盘、年度财务报告、信息安全基线、数据合规指南、入职 SOP；"
        "覆盖单跳/多跳/数值/表格查询与无答案负例。",
        "doc_types": [
            "legal_statute",
            "hr_policy",
            "finance_policy",
            "technical_manual",
            "incident_report",
            "financial_report",
            "security_baseline",
            "compliance_guide",
            "runbook",
        ],
        "source_policy": "法规题逐字取自 v2 并保留原始 source_url；新增 8 篇文档为本项目自建评测语料"
        "（非真实企业文件、非外部法规），用于覆盖更多体裁、表格与跨文档干扰。",
        "label_policy": "v2 法规题保持 human_label=true / human_verified；新增 190 题与 12 条负例"
        "为机器预标注（human_label=false / machine_prelabeled），需人工抽检后升级。",
        "limitations": "新增文档为合成语料，不代表真实企业制度；未包含扫描件 OCR 版面；"
        "金标答案由原文句段抽取，存在按关键词匹配即可命中的风险，需结合 RAGAS 指标与人工抽检解读。",
        "sources": len({d.get("source_url") for d in documents if d.get("source_url")}) or len(documents),
        "documents": documents,
        "queries": queries,
        "negative_queries": negatives,
    }


if __name__ == "__main__":
    corpus = build()
    V3_PATH.write_text(json.dumps(corpus, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"wrote {V3_PATH}: documents={len(corpus['documents'])} "
        f"queries={len(corpus['queries'])} negative={len(corpus['negative_queries'])}"
    )
