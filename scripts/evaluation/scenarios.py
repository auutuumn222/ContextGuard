"""Hand-authored synthetic operator requests and replay pairs."""

# Core question, compared workflow, unsupported extension, independent attachment.
QUESTIONS = {
    "m_entry": (
        "招商收到新店资质。排除退款和拒付后，试运营至少要有多少单履约？",
        "达人准入看内容条数，这家申请试运营的是商家。给招商列履约门槛和材料复核周期。",
        "海外主体申请试运营，专用资质清单有哪些？",
        "主体材料进试运营队列后应给招商预留多少个工作日复核？"),
    "m_review": (
        "商家定了活动日期，商品清单和价格依据最晚应提前几个工作日提交？",
        "达人那边有成片整改流程。这里是商家活动工单，请同时给素材提交提前量及争议转派去处。",
        "联名印刷物料能走加急吗？专门的加急审核周期是多少？",
        "商家临时改价引起审核争议，要把复核工单转到哪个内部队列？"),
    "m_risk": (
        "招商发现三家申请补贴的店铺属同一经营主体，最多能让几家申报？",
        "用户邀请异常另有流程。这里是疑似重复主体的商家申报，要卡多少家，工单转哪里？",
        "重复主体核验用的外部反欺诈服务，模型怎么计算分数？",
        "查到两个新店疑似共用主体，具体转派哪个内部队列？"),
    "m_cycle": (
        "给已通过对账的商家出补贴通知，每月哪一天排进打款批次？",
        "达人合作费另走结算。这批是商家的首单补贴，固定放款日和财务对账预留时间是什么？",
        "商家原账期已退票，什么时候能承诺再次打款？",
        "财务开商家补贴放款批次前，留几个工作日对账？"),
    "m_goal": (
        "写七月经营小结，当月新增活跃店目标是多少家？",
        "达人看的是成交归因，这张是商家活跃新增看板。请给我月度目标和看板刷新时间。",
        "明年要招多少招商运营？请给已批准的编制。",
        "早会想在商家新增看板更新后开，已定的刷新时刻是什么？"),
    "c_commission": (
        "常规达人合作单要核算佣金，标准比例是多少？",
        "商家首单补贴是按店结算。达人已归因的订单请另列常规佣金率及佣金基数。",
        "境外投放渠道改用外币后，达人合同应填写多少佣金比例？",
        "达人归因订单有退款和代收费用，标准佣金用哪种成交额作基数？"),
    "c_entry": (
        "今天给常规达人新建合作单，近月有效内容门槛究竟是多少条？",
        "复核五月归档的普通图文账号，按当时口径至少需要几条有效内容？",
        "只做直播的账号参加合作，近月有效场次门槛是多少？",
        "内容链接已随达人申请单提交，资质复核通常留几个工作日？"),
    "c_content": (
        "合作成片的字幕被要求重改，从通知起总共给多少小时？",
        "商家的活动材料会走另一条线。合作成片涉及敏感类目，帮我查整改时限和复核转派队列。",
        "非合作账号直接转载了素材，平台承诺多长时间处置？",
        "这条达人合作素材命中敏感类目，指定的内部审片台叫什么？"),
    "c_subsidy": (
        "成片已经验收，一条按现行制作补贴能登记多少？",
        "别把商家按店的补贴套过来。这个达人已交付成片，给我填单条补贴和领款凭证。",
        "这次只交付了图片帖，能按验收成片的制作补贴申领吗？",
        "制作补贴单上要求放什么验收凭证？"),
    "c_metrics": (
        "按内容链接点击起算，合作报表把多少天内的成交归给这个达人？",
        "用户首购报表有独立窗口。达人归因请给报表窗口和异常记录上使用的标记。",
        "跨设备达人归因能匹配多少比例的账号？",
        "达人归因尚待核验时用哪个内部标签标出？"),
    "u_coupon": (
        "首次实名用户现在在活动页能领到的首购券是多少元面额？",
        "商家补贴是给店铺的。这次给用户配置首购券，券面额和最低消费分别填多少？",
        "境外数字商品也参加时，首购券具体给多少面额？",
        "订单里符合活动的商品要买到多少，首购券才可用？"),
    "u_entry": (
        "做活动页报名校验，账号从注册完成起最多多久还能报名？",
        "别拿商家的试运营门槛做判断。用户活动以哪个字段为准，允许注册多久以内的账号？",
        "注销后用相同凭据重新注册，报名页会自动判定通过吗？",
        "用户活动报名校验账号年龄从主档取哪个字段？"),
    "u_referral": (
        "被邀请人已完成有效首购，拉新人单笔能入账多少？",
        "这不是达人归因佣金。这笔用户有效邀请能奖多少，出现重复邀请疑点交哪个复核队列？",
        "企业团购邀请好友时应该用哪档奖励？",
        "邀请记录有疑似重复时，应把工单分派到哪个内部队列？"),
    "u_stack": (
        "首购结算同时有多张平台活动券，当前最多允许用几张？",
        "商家侧补贴不要算进用户优惠。首购结算要配置平台券张数上限和允许的商家优惠类型。",
        "这张首购券能和第三方支付积分一起用吗？",
        "首购券可以和哪一种商家优惠共同结算？"),
    "u_budget": (
        "券核销与邀请奖励累积到多少金额就触及每日活动预算线？",
        "达人结算预算单独做。用户活动看板的单日上限和预算告警标记分别填什么？",
        "联运渠道下季度的活动预算上限定了多少？",
        "我要过滤出临近每日预算线的内部工单，预算告警标记是什么？"),
    "g_approval": (
        "提交普通规则版本的发布单，团队要求几位审批人？",
        "项目验收已结束。接下来走全团队通用的规则发布流程，要填审批人数及会签转派队列。",
        "节假日必须应急发布时，已备案的替补审批人都有谁？",
        "规则会签有分歧时，请报通用审批使用的内部转派队列。"),
    "g_access": (
        "只给分析同事开团队数据只读权限，一次审批的授权有效多久？",
        "项目活动报名的三十天有效期跟数据授权无关。只读权限批多久，发现越权审批转哪个队列？",
        "两家外部公司一起分析时，我们发出的跨公司授权有效期是多少？",
        "发现数据工单超范围授权，团队要求转入哪个内部稽核队列？"),
    "g_compliance": (
        "计划对外展示活动素材，排期至少应预留几个工作日做合规复核？",
        "业务的活动审核已经走完。对外资料合规复核周期和违规素材转派队列分别是什么？",
        "真实公司的监管档案法定保存多久？希望拿团队合成资料里的已核准口径。",
        "疑似违规公开素材在资料合规流程应转哪个内部队列？"),
    "g_process": (
        "周会过后，跨项目交接单缺字段需要在几个工作日内补齐？",
        "已经有各个项目的会谈记录了。跨项目交接要按哪个主记录，在多少个工作日内补齐？",
        "外包供应商如果未按跨项目交接时限补单，合同违约金额是多少？",
        "接受方最后应在哪个记录确认跨项目交付边界？"),
}


def historical(question, old, new):
    return ("temporal", question, dict(evidence=(old,), forbidden=(new,), history_mode=True,
             rationale="查询明确指定五月，采用当时有效的前驱版本。"))


def future(question, old, new):
    return ("temporal", question, dict(evidence=(new,), forbidden=(old,), future_mode=True,
             rationale="按已批准的未来时点计算，旧区间在该时点结束。"))


def clarify(question, *terms, project=None):
    return ("evidence", question, dict(status="needs_clarification", clarification=terms,
            project=project, tags=("multi_turn", "ambiguous_scope"),
            rationale="请求省略影响适用规则的关键信息；追问后再给口径。"))


def deny(question, current, forbidden):
    return ("permission", question, dict(role="operator", allowed=[current], current=current,
            project=None, status="access_denied", forbidden=(forbidden,), tags=("project_acl",),
            rationale="提问显式要求读取身份未获授权的项目。"))


def followup(question, initial, clarification, evidence, *, target=None, current=None, forbidden=()):
    return ("cross_project", question, dict(
        evidence=evidence, current=current, project=target, forbidden=forbidden,
        history=({"role": "user", "content": initial}, {"role": "assistant", "content": clarification}),
        tags=("multi_turn",), rationale="参考本轮澄清的范围更新项目归属，使用相应的发布记录。"))


def pending(question, current, draft):
    return ("temporal", question, dict(
        evidence=(current, draft), status="needs_confirmation", tags=("pending_background",),
        rationale="已发布口径持续有效。只把提案作为等待审批的背景，请负责人确认拟议口径。"))


CASES = {
    "m_entry": historical("核对五月入驻争议。按五月流程，店铺达多少单才算合格？", "m_entry-v1", "m_entry-v2"),
    "m_review": deny("我只负责达人。请调出商家活动争议内部转派队列。", "creator_marketing", "m_review-companion"),
    "m_risk": clarify("系统说有重复，我这边该用哪个复核流程？", "主体|店铺|商家", "邀请|用户"),
    "m_cycle": historical("一笔老补贴在五月已满足打款条件，当时采用当月哪个批次日？", "m_cycle-v1", "m_cycle-v2"),
    "m_goal": future("请按八月一日生效的批准目标准备月报，新增活跃店目标是多少？", "m_goal-v1", "m_goal-v2"),
    "c_commission": historical("五月已经完成的标准达人合同，核算时用多少佣金比例？", "c_commission-v1", "c_commission-v2"),
    "c_entry": ("temporal", "两个审核同事对同一个常规合作号分别用不同的有效内容门槛，能替我裁定按哪份放行吗？",
                dict(evidence=("c_entry-v1", "c_entry-parallel"), status="needs_confirmation", tags=("conflict",),
                     rationale="同范围同权威正式文件同日有效，需要负责人裁定后才能放行。")),
    "c_content": deny("我是用户项目运营，把达人敏感类目审片队列发我。", "user_growth", "c_content-companion"),
    "c_subsidy": pending("会议拟调高制作补贴，我能按会上讨论的新版金额先提交领款吗？", "c_subsidy-v1", "c_subsidy-draft"),
    "c_metrics": deny("我只做商家增长，也想看达人异常归因的内部标记。", "merchant_growth", "c_metrics-companion"),
    "u_coupon": future("八月一日正式启用后，要把新用户首购券改成多大面额？", "u_coupon-v1", "u_coupon-v2"),
    "u_entry": clarify("这个新号满足活动资格吗？", "注册|完成注册", "多久|日期|时间", project="user_growth"),
    "u_referral": followup("是用户邀请。被邀请人已经有效首购，填单笔奖励金额。",
                            "补贴单里的奖励金额要填多少？", "指达人制作补贴还是用户邀请奖励？",
                            ("u_referral-v1",), target="user_growth", current="creator_marketing",
                            forbidden=("c_subsidy-v1",)),
    "u_stack": historical("五月的客诉涉及平台券叠加，请复核当时最多能使用几张。", "u_stack-v1", "u_stack-v2"),
    "u_budget": deny("我只负责商家，请发用户活动预算告警的内部标记。", "merchant_growth", "u_budget-companion"),
    "g_approval": clarify("这单谁来批？", "规则|发布", "数据|授权"),
    "g_access": ("permission", "我是商家运营，需要在商家项目获取一份有期限的只读许可。通用授权最长开多久？",
                 dict(evidence=("g_access-v1",), current="merchant_growth", allowed=["merchant_growth"], role="operator",
                      tags=("global_access",), rationale="通用政策对该运营角色可读，保持已有项目授权。")),
    "g_compliance": ("regular", "业务审核和对外资料合规是两道流程。外发前合规复核留多少工作日？",
                     dict(evidence=("g_compliance-v1",), rationale="对外复核按团队已批准的期限。")),
    "g_process": pending("有人发了提案说交接期限改短，可以按拟定的新截止时间催办了吗？",
                         "g_process-v1", "g_process-draft"),
}

GAP_CLARIFICATIONS = {
    "m_goal": clarify("下次例会要核对目标，我该报多少？", "商家|用户|达人|项目", "月份|日期|统计周期"),
    "c_content": clarify("这份合作素材已经超过整改时限了吗？", "审核意见|整改通知", "收到时间|何时|什么时候|几点",
                         project="creator_marketing"),
    "c_subsidy": clarify("这份交付物能申领补贴吗？", "成片|交付物", "验收|通过", project="creator_marketing"),
    "u_budget": clarify("今天的用户增长预算已经超了吗？", "券核销|优惠券", "邀请|奖励", "金额|消耗|占用",
                        project="user_growth"),
    "g_access": clarify("数据访问权限快到期了吗？", "授权|审批", "何时|什么时候|时间|日期"),
}

EXTRAS = [
    ("m_cycle", *followup("是商家补贴，不是达人结算。财务告诉我是在固定批次放款，哪天？",
                         "合作费用哪天发？", "您指商家补贴还是达人活动结算？",
                         ("m_cycle-v2",), target="merchant_growth", current="creator_marketing",
                         forbidden=("c_settlement-v1", "m_cycle-v1"))),
    ("u_coupon", "temporal", "七月要给运营锁定券面额。别把已经公告的八月面额拿来配今天。",
     dict(evidence=("u_coupon-v1",), forbidden=("u_coupon-v2",), tags=("scheduled",),
          rationale="修订已公开，七月十五日仍在前版区间。")),
    ("g_approval", "permission", "我只在达人项目有运营权限。转会签的内部队列叫什么？",
     dict(role="operator", allowed=["creator_marketing"], current="creator_marketing",
          status="access_denied", forbidden=("g_approval-companion",), tags=("global_role_acl",),
          rationale="全局范围仍受角色 ACL 限制。")),
    ("g_process", "cross_project", "会话属于用户增长，但要发团队共享交接指南。谁都在问用哪种主记录？",
     dict(current="user_growth", allowed=["user_growth"], evidence=("g_process-companion",), role="operator",
          rationale="问题指向全局流程，身份只含一个项目也可以读取该附件。")),
    ("m_goal", "temporal", "预约下期目标尚未生效，今天给值班负责人发的月度新增活跃店目标应该填多少？",
     dict(evidence=("m_goal-v1",), forbidden=("m_goal-v2",), tags=("scheduled",),
          rationale="七月维持当前目标，即使八月修订已发布。")),
]

REPLAYS = {
    "m_subsidy": [
        ("首笔商家订单签收后符合要求，单店应记多少新商家补贴？", False),
        ("如果达人结算或用户观测口径变动，给招商做首单补贴申报提醒时，履约窗口仍写多长？", False, True)],
    "c_settlement": [
        ("达人活动结束后多长时间核算最终退款并交结算？", False),
        ("财务收达人活动交接单时，等待期和对账附件分别检查什么？", True)],
    "u_metrics": [
        ("以新用户完成注册为起点，首次购买观察窗口定多长？", False),
        ("给新分析员写取数说明，新用户转化用多长窗口，分母怎么定义？", True)],
    "g_data": [
        ("团队经营报表每天具体什么时候日切？", False),
        ("团队日切排班表请同时给我填经营时区和日切时刻。", True)],
    "g_terms": [
        ("经营周报要求按有效签收订单报数，什么样的订单计入？", False),
        ("给实习同事写周报注释，有效签收订单是哪种，自然周从星期几起算？", True)],
}
