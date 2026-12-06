# 青禾社区艺术基金配捐工作台

财务在周末义卖前登记甲、乙两个专项的赞助到账。活动台用义卖收据上的整数捐款额核定配捐。收款员根据原承诺或已领取的离线券实付，财务按原执和实际专项核账。两端通过 HTTP 往来，各自保管 SQLite 账本，使用 Python 3.11 标准库。收款台领券后即使联系不到活动台，也能按券许可实付。

## 本地运行

`python3 -B serve_pair.py --port 8101` 启动两端，输出各自地址，并在临时目录初始化两份账本。`/balances/weekend` 可用于检查配捐端是否就绪。服务只监听 `127.0.0.1`。`.pointwise-runtime.json` 采用 version 1 和 kind api。setup 为初始化命令数组，start、verify 和 demo 为 argv 数组，readiness_path 为配捐端的本地探测路径。

需要保留账本时，可在两个终端启动服务，将 `RUN` 替换为同一个已存在的本地可写目录。

```sh
python3 -B -m promises.http serve --db RUN/allocation.sqlite3 --port 8101 --cashier http://127.0.0.1:8102
python3 -B -m cashier.http serve --db RUN/cashier.sqlite3 --port 8102 --allocation http://127.0.0.1:8101
```

`init --db PATH` 可单独初始化一端。配捐端支持 `--fixture PATH`。重复初始化保留到账、更正、原业务及本地修改的项目条款。默认夹具的场次为 `weekend`，甲 `A` 和乙 `B` 各有 1 单位期初到账，样例向各专项再录入 3 单位。

## 业务规则

1. 入款批号全局唯一，同参返回原批，改参冲突。项目获准专项为条款与场次专项的交集。配捐金额取捐款额乘整数倍率与单笔上限的较小值。无适用条款或无获准专项时，核定失败。
2. 新申请只在每种仍可能的实扣结局下均能与已有承诺共同兑现时成立。普通承诺可分摊至两项获准专项，各可能结局可以有不同分摊。仅有部分结局可兑现时，原申请待核。所有结局均不可兑现时，返回资金不足。待核申请不形成义务，同参可按原申请号继续。明确资金不足是该申请号的最终裁决，后续增加资金可另用新号办理。
3. 同场只保留一张未结券。签券后，每个获准专项的实际兑付结局都须仍可兑现既有承诺。领券后一次实扣全额计入所选的一个获准专项。活动台核回之前，应考虑券尚未实扣及在各获准专项实扣的可能。
4. 普通兑付若找不到当前可以执行且在各可能结局下都能保住其他承诺的分摊，则按原号待核，不产生实扣。分摊以首次实扣为准。后续承诺与在途兑付交错办理时，实扣和已经成立的承诺仍须同时有足额资金。实扣是否发生无法查实时可按原号待核或续办，同号异参冲突。一个来源只能首次实扣一次。重开后，同参重投可领回实际分摊和首次实扣序号。
5. 活动台用兑付原号核回原执，更新账面并保留实际扣款出处。收款端原执可独立查看。结场按实扣序号列出逐笔分录、有效到账和专项合计。账本不可查或有待查实扣时，结场原号待核。待核申请与未使用许可不计入实扣。已签结单按原号读取，新入款和后到实扣不改写旧结单。

到账更正按原批追加。同一更正号同参返回原结果。调减后本批有效额须非负，专项资金仍须覆盖实际扣款和有效义务。调增使用正值。

```sh
python3 -B -m promises.http correct --db RUN/allocation.sqlite3 --batch-id top-a --correction-id check-a --delta -1
```

## JSON 接口

标识符为以英文字母或数字开头的 1–80 字符字符串，后续允许英文字母、数字、点、下划线和连字符。`funds` 是含一项或两项的集合，以数组表示。金额为正整数，最大值为 9223372036854775807，布尔值和小数无效。零分摊项不写入实扣。兑付请求号以及各自类型的到账批号、申请号、券号和结单号在服务库内唯一。

| 端 | 方法和路径 | JSON 参数或结果 |
| --- | --- | --- |
| 配捐 | `POST /deposits` | `session`, `fund`, `batch_id`, `amount`。返回原到账事实。 |
| 配捐 | `POST /assessments` | `application_id`, `project_id`, `donation`。返回 `assessment_id`、专项、场次和金额。 |
| 配捐 | `POST /promises` | `session`, `application_id`, `amount`, `funds`。返回 `committed`、`fulfilled`、`pending` 或 `insufficient`。 |
| 配捐 | `GET /promises/{application_id}` | 读取承诺或已登记的申请裁决。 |
| 配捐 | `GET /balances/{session}` | 读取有效到账、已核回实扣、担保、可用额、未付承诺和待核申请。 |
| 配捐 | `POST /vouchers` | `session`, `voucher_id`, `amount`, `funds`。返回离线许可。 |
| 收款 | `POST /voucher-pickups` | `voucher_id`。领取离线许可。 |
| 收款 | `POST /redemptions` | `request_id`, `session`, `kind`, `source_id`。`kind` 为 `voucher` 时另传 `fund`。`kind` 为 `promise` 时，`source_id` 为承诺申请号。 |
| 两端 | `GET /receipts/{request_id}` | `paid` 原执含 `sequence` 和实际 `allocations`。未核实时可返回 `pending`。 |
| 配捐 | `POST /closings` | `session`, `statement_id`。返回 `signed` 或原号 `pending`。 |
| 配捐 | `GET /closings/{statement_id}` | 读取固定结单或原号待核原因。 |

成功返回 200，待核返回 202，非法输入返回 400，未知记录返回 404，同号异参、确定资金不足或相冲业务状态返回 409，不合格核定或越出许可返回 422。基线转接器可以阻断指定端点或在实扣后扣留 HTTP 回包。实际业务计算和落库仍走服务入口。

## 事故演练与回归

甲、乙各到账 4，一笔可跨款的普通承诺金额为 3。收款员用券实付 2 后失答，活动台暂时无法核回。若此时申请甲专用 3，活动台应返回待核。查实券扣甲后，同号应返回资金不足。另一班次查实券扣乙后，原申请可成立，普通 3 必须从甲扣 1、乙扣 2，甲专用 3 应足额兑付。

若将新申请改为甲专用 2，其成立时无须等待券的结果。只要券的结果仍不可查，这两笔承诺虽然都能付，普通 3 却没有可立即实扣的分摊。查实扣甲后普通 3 全扣乙。查实扣乙后普通 3 必须跨款。两个班次的甲专用 2 均须足额兑现。

```sh
python3 -B incident.py
python3 -B incident.py --contract
python3 -B check_project.py
python3 -B -m unittest discover
python3 -B -m tests.support
```

默认演练检查甲专用 3 的两个班次。`--contract` 追加甲专用 2 的两个班次。演练使用独立临时账本，核对待核和已付、实际分摊、失答后原号重投与异参冲突、结场及历史读回。退出码 1 表示观测到业务偏差，退出码 2 表示演练调用或环境异常。原样例仍通过 `examples/requests.json` 中的请求演示正常业务。
