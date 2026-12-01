# 幂等请求副作用收据台

图册印前服务收到重试后，需要辨认它是否是同一份叠印请求，并解释已经施加的叠印、缓存失效和通知。客户端可以换请求键，副作用模拟器可以在已提交后丢失应答，印版委员会和操作台可以审批各自的应答契约。

使用 Python 3.11+ 标准库及 SQLite，从项目根目录运行，不需要安装依赖。

```powershell
python -B -c "import effectdesk; print(effectdesk.__file__)"
python -B -m effectdesk --db atlas.sqlite demo
python -B -m effectdesk --db atlas.sqlite inspect harbor-job
python -B -m effectdesk --db atlas.sqlite audit
python -B -m unittest discover -s tests -v
```

演示依次出现 `coalesced`、两种 `remote_unknown`、`withheld`、`provisional`、`recovery_required`、`complete`、`retired` 和 `expired_key`。`fixtures/atlas.jsonl` 是可单条执行或用 `load FILE` 顺序导入的合成输入。三套业务入口分别处理请求识别、副作用传输和应答保留，每个操作在事务内单独提交。PowerShell 示例中的 JSON 可以通过单引号传入，也可用 `load` 避免不同终端下的参数转义差异。

| 入口 | 可用操作 | 持久化对象与决策 |
| --- | --- | --- |
| `identity ID OP JSON` | `contract`, `submit` | 合约、请求、键声明。安装连续不可变版本，比较带租户的请求键及语义身份。 |
| `effects ID OP JSON` | `plan`, `send`, `reconcile` | 意图、模拟器投递与终态、本地收据。绑定 nonce，判断可重投、已施加或永久拒绝。 |
| `responses ID OP JSON` | `profile`, `respond`, `advance`, `retire` | 应答授权、发布状态、清理封存证据。决定何时可发布，何时允许清理当前响应。 |

## 请求与投递

`submit` 接收 `tenant`、`operation`、`client_key` 与 `body`。`body` 需含 `artifact`、`edition`、`sheets`，可附 `trace`。标识做 NFKC、去首尾空白与 casefold，页集合排序去重，图册沿契约别名链归一。请求语义包含范围、副作用义务和规范化正文。相同字节可因新合约语义映射而产生新请求。相同键跟随旧合约重验，语义兼容的新版可以加入旧请求并继承原版本、期限与收据。

`plan` 压入带稳定 nonce 的全部副作用意图。`send` 模拟 `ack`、`timeout_before`、`lose_ack` 或 `reject`，保存模拟器终态和投递次数。`reconcile` 从模拟器查询 nonce，或验证显式 `proof`。没有终态的超时允许使用原 nonce 重投。丢应答的已提交终态可在重新打开库后取回。重复投递维持第一次终态，`inspect` 显示本地已经掌握的凭据。

## 应答与期限

`profile` 必须有与发布者不同的受众批准。`all_receipts` 等待所有终态；`provisional_receipt` 在至少一个已施加的本地收据存在时可交付带明确 pending 的临时应答。应答按请求、受众配置及当前证据汇总，重传不会改写已发布的证据视图。必选效果的永久拒绝进入最终失败应答，建议效果拒绝仍随完整应答披露。

`advance` 推进逻辑时钟。到期后禁止加入和新建原请求的意图，允许继续恢复已建意图。`retire` 要求所有已建意图都有本地终态收据，再释放活跃语义身份并清除当前请求与应答投影的正文。旧客户端键仍绑定到已清理的请求，新的键可以开始新一轮语义请求。

## 审计和运行边界

每条输入行包含 `id`、`op`、`args`。同 ID 同内容保持幂等，同 ID 异内容拒绝。批量输入逐条提交，恢复时重复送入同一个文件即可。`audit` 在新 SQLite 文件中只按原始输入顺序运行，核对每个历史结果及全部业务表。`snapshot` 可用于查看业务投影。

模拟器与中间件的证据分属数据表，调用用不同事务模拟崩溃间隔，数据库仍为单机单文件。角色名和逻辑时间由合成输入声明。此清理仅清除活跃投影，收据与原始审计日志均保留，所以不能视为物理数据销毁。运行范围为图册变更请求的中间件幂等及收据，业务处理止于外部副作用的终态反馈。

## 实际叠印层

`impressions ID impression JSON` 用 `request_id`、`sheet_set` 和 `pigment` 记录已取得本地收据的叠印。`impressions ID plate JSON` 用 `tenant` 和 `sheet_set` 读取该租户实际已经叠上的各页印层。

## 整帖装订承诺与准入

`effectdesk/signatures.py` 把已完成印次实收为不可拆的整帖：`Signatures.stage(name, impression_db, run, leaves)` 核对印次收据与双面页全集后入架，`available()`/`claimable()` 辨别其时仍在架（`used=0`）的可领整帖；架上同时至多四份实物帖（`MAX_ON_RACK=4`，装走的原帖保留行与收据但不再占架）。整帖只有两种合法方向：`orient_whole_signature(leaves, False)` 原样，`orient_whole_signature(leaves, True)` 先倒转叶序再翻每一叶（如 `[[p6,p5],[p4,p3]]` → `[[p3,p4],[p5,p6]]`）；不存在逐叶翻向而保留叶序的方向。

`effectdesk/binding.py` 的 `Bindery.bind(name, outer, inner, arrangement, target)` 仍在一个 `BEGIN IMMEDIATE` 事务里真实领走两帖（仅 `used=0` 可开）、按 `nest`（外包中插）或 `series`（先外后内顺读）产出阅读并与工单目标验收，成功后写入 `bound` 并把两帖置 `used=1`。

新增装订承诺与实作入口：

- `BindingOrder(name, target, arrangement, approved_by=None)`（别名 `WorkOrder`/`Commitment`）是一份工单承诺，`arrangement` 是该工单唯一准许的装法；也接受同形状 dict。
- `Bindery.commit_order(order)` 持久化承诺到 `work_orders`，同一工位只允许一份 `committed` 当前工单，完结后才可开新单；`current_order()`/`order_record(name)`/`orders()` 可查，冷开后仍在。
- `Bindery.precheck(order)`（别名 `admit`/`preview`，布尔探针 `can_fulfill`）是只读预检：只枚举架上两个不同实物帖与两种整帖方向、只按工单准许的装法组装，返回含所选 `[name, turned]` 与印次收据的计划；无合法实物实现即抛 `ContractError`，不写任何表、不消耗实物。
- `Bindery.fulfill(order)` 或 `Bindery.fulfill(name=...)`（别名 `execute`/`dispatch`/`bind_order`）先预检挑帖，再用所选两帖调用真实 `bind` 领走原件并验收，最后把承诺记为 `fulfilled`。预检后若原件已被另一工单占用，`bind` 会以 `signature is not available` 拒绝，已消耗的帖不能被借去再装另一件。

`tests/test_binding_admission.py` 按 O/I/J 页序、两类装订单争用同一架料、两份同初态库各走一条、冷开后 O2/J/I2 新印次接力与四份在架/一份当前工单限制逐条验收；`python -B -m unittest discover -s tests -v` 全部通过。
