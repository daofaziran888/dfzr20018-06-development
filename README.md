# 中药材种植溯源管理平台

种植户、质检员和采购商协作管理中药材从种源选育、田间管理、采收加工到流通溯源的全链条数据，确保每批药材可追溯至具体地块与农事操作。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/IrrigationView.vue     灌溉安排入口（额度核销/申请/安排）
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/water.py             灌溉用水额度核销领域逻辑
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 种源管理 | `seed_source` | 种源档案 | 品种名称、种源产地、供应单位 |
| 地块台账 | `plot` | 种植地块 | 地块编号、面积亩数、土壤类型 |
| 农事记录 | `cultivation` | 农事台账 | 操作类型、操作日期、使用农资 |
| 农药施用 | `pesticide` | 施药记录 | 农药名称、稀释倍数、施用面积 |
| 施肥管理 | `fertilizer` | 施肥记录 | 肥料名称、施用量、施用方式 |
| 灌溉排涝 | `irrigation` | 灌溉记录 | 灌溉方式、用水量、灌溉时段 |
| 灌溉用水核销 | `irrigation_reconcile` | 核销单 | 核销单号、批准额度、水表读数、实际用水、剩余额度 |
| 地块日灌溉额度 | `irrigation_quota` | 日额度 | 地块、额度日期、日额度、版本号 |
| 灌溉用水申请 | `irrigation_request` | 用水申请 | 申请单号、时段占位、排程结果 |
| 灌溉用水安排 | `irrigation_arrangement` | 用水安排 | 安排单号、安排水量、执行状态、关联核销单 |
| 生长观测 | `growth` | 观测记录 | 观测日期、株高厘米、叶片数 |
| 采收记录 | `harvest` | 采收批次 | 采收日期、采收部位、鲜重公斤 |
| 产地加工 | `processing` | 加工记录 | 加工方法、加工日期、成品名称 |
| 质量检测 | `quality_test` | 检测报告 | 检测项目、检测标准、检测结果 |
| 仓储管理 | `warehouse` | 入库记录 | 批次编号、入库数量、仓储条件 |
| 溯源码 | `trace_code` | 溯源码 | 溯源码号、关联批次、生成日期 |
| 认证管理 | `certification` | 认证档案 | 认证类型、认证机构、发证日期 |
| 采购订单 | `purchase` | 订单 | 采购商、药材品种、订购数量 |
| 出库发运 | `shipment` | 发运单 | 发运批次、承运单位、发运日期 |
| 退货处理 | `return_order` | 退货单 | 退货原因、退货数量、申请日期 |
| 行情监测 | `price_trend` | 行情数据 | 药材品种、市场报价、报价日期 |
| 产量年报 | `annual_output` | 年报统计 | 统计年度、总产量公斤、平均亩产 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
- 灌溉用水额度按“地块 + 日期”独立核算：额度更正只生成新版本，不改变已发核销单的批准额度快照；
  跨午夜泵送按实际日期和实际地块拆成两段分别核销；补报读数只按增量扣水。

## 灌溉用水核销

地块台账每行提供“灌溉安排”入口（`/irrigation_water`），按以下顺序办理：

1. 登记地块日额度（同日再次登记即为更正版本）。
2. 签发核销单：按水表原读数、水表读数核出实际用水；跨午夜填首日/次日夜地块和午夜读数，两段分别落单。
3. 回传实读：待回传单按读数控销；已核销单再补报只记差额，同一读数重复补报不再扣水。
4. 提交用水申请：实读未回传时写入地块排程，标明“已占最后时段未授权用水”或“未占位须重新预约”；
   实读核清且额度够时才转成可执行的用水安排。
5. 用水安排开始执行前会再次校验当天地块上限和剩余额度，超限安排不得开始执行。

相关查询接口：

- `GET /api/irrigation/quota?plot=PLOT-001&date=2026-12-04`：当日生效额度、已核实际、剩余额度。
- `GET /api/irrigation/slips?plot=PLOT-001&date=2026-12-04`：核销单的批准额度和实际用水。
