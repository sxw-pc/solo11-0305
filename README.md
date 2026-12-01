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

## 暗房用灯方案

`Platen`（`effectdesk/exposure.py`）是持久化灯架：`mount` 从真实印次上架两格底片，架上最多三块未显影实物；`configure` 安装一次性档片的透光档，档片柜最多五张，重配已有档不占新槽。`pulse` 在一个事务内按档片对架上所有未显影板同时累加剂量并把档片置为耗尽，已显影离架的板不再收到任何剂量；档片耗尽后即使重开库、合法重配其透光值也不能再闪，原剂量不可改变。`preview` 是同一套规则的只读投影，不耗档、不改剂量。

`Developer`（`effectdesk/develop.py`）的 `develop` 只在两格实际累计剂量各自落在允差内时签出实物并把板拿离灯架，总剂量相同不能替代分格验收，也不能从另一块板借剂量或凭预演结果签出；`inspect` 是其只读预检，不出显影证。`LampPlan` 把显影单编成档片序列：`rehearsal` 基于真实持久状态在内存里逐档预演整串闪光（不花档、不出证），`feasible` 判断目标板能否实签，`execute` 再按同一序列真闪并实签。

四张档 A、B、C、D 无法同时兑现两单：穷举所有档片子集，只有 `C、D` 能把 X 做到 `(2,2)`，只有 `A、B` 能把 Y 做到 `(2,2)`，两者互斥，需工头独立批准优先制。已签出的板凭新档（如 E）再显影另一块板时，原显影证与冻结剂量保持不变，未交板沿用其此前实际累积的剂量继续累加。
