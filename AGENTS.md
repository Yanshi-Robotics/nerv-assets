# AGENTS.md · nerv-assets (formerly alice-house)

> 本仓 = NERV 的 `nerv-assets/` 子模块。`<world>/world.yaml` + `guidance.md` 是给 NERV 的世界描述（`assets_root: nerv-assets` 相对 NERV 仓根）；场景与机器人本体资产照旧；⛔ 不放策略。
 · 本仓的 agent 入口

先读这一份，然后直接跳到你这次要用的那一节——不必通读。

## 这个仓是什么（以及不是什么）

**nerv-assets** 是 MuJoCo 住宅场景与机器人本体资产库，也是 NERV 的 nerv-assets 子模块。
布局定义生成建筑、家具和真实碰撞；本仓提供原生漫游检查工具，不运行常驻服务，也不存运动策略。

住宅场景当前维护 **apt**（曼哈顿两层复式、四时段与可交互家具）和 **house**（三层山坡豪宅与封闭宅地）。
旧编号地图已退役；恢复版本、迁移范围与保留功能见 [迁移说明](docs/residences/migration/README.md)。
城市和时段环境在 `scenes/environments/`，不再依赖旧公寓布局。第三方家具字节在忽略目录中，
裸 clone 可生成基本碰撞版本；详细外观及家具凸分解需按 README 准备本地资产。

## 任务 → 去哪查

| 你想…… | 改 / 读 | 为什么是这个 |
|---|---|---|
| 改屋子（房间、门窗、家具、出生点） | `scenes/<场景>/layout.py`，然后重跑 `tools/make_house.py --scene <场景>` | `build/<场景>-<机器人>.xml` 是**产物**，手改会被下一次重跑覆盖 |
| 加一个新地方 | `scenes/manifest.py` 追加一条 + 建 `scenes/<key>/layout.py` | 变体名与产物名的规则住 `scenes/manifest.py`，⛔ 别在别处再拼一份 |
| ⭐ 让某件家具有**真碰撞**（不是一个实心盒） | 在 `decor/hulls.py` 的 `COLLIDE` 里登记 → 跑 `python -m decor.hulls`（在托管工具锁中声明 `coacd` 与 `trimesh`） → layout 里给它 `F.mesh_piece(..., collide=True)` | 部件是**按材质**拆的、MuJoCo 又只取凸包，所以"把 contype 打开"没用（实测凸度只有 0.12–0.30）。⛔ 凸块必须带 `solref`，否则快速撞击穿模而慢速测试全绿 |
| ⭐ 让机器人**坐得下**某件家具 | layout 里加 `SEATS` 条目；沙发用 `F.sofa()` 手写基本体（⛔ 别用真网格） | 座面高上限 **0.36 m** 是从 G1 腿长实测出来的（0.40 滑落 / 0.45 直接倒）；而 `_fit_scale` 只做均匀缩放，压座面会把整件缩成玩具 |
| ⭐ 摆一个姿态出图 / 做判据 | layout 的 `SIT_POSES`（**按关节名**）+ `scenes/apply_pose.py` | 产物里的机器人站在世界原点，静态渲染拍不到"坐着"；⛔ 按下标声明会随机器人型号静默错位 |
| ⛔ 改楼梯 | **先读 [`scenes/house/楼梯设计.md`](scenes/house/楼梯设计.md)**，再改 `layout.py` 顶部那几个参数 | 一部双跑楼梯 = 五段、其中两段是平台；踏板数 = 踢面数−1。这两条都栽过跟头，尺寸全是推出来的，单独改一个会让别处悄悄对不上 |
| 自己进去看看 | `python tools/walkthrough.py --scene house`（`T` 透视 / `F` 飞行 / 数字键跳层） | 第一人称漫游，带碰撞与重力；`--selftest` 是不开窗口的自动版 |
| 场景改完验一下 | `python tools/check_scene.py` | 它**查产物不查声明**（射线实测楼梯能不能走），必跑 |
| 摆家具怕挡路 | 摆完跑一次 `check_scene.py` 看「可通行性」那项 | 判据是**整层只准有一个连通块**——⛔ 不是"两件家具之间多宽"，那种问法会被床头柜↔床炸出上百条假阳性 |
| 机器人该站哪 | layout 的 `ROBOT_HOME_XY` / `ROBOT_HOME_YAW`（「保姆间」） | ⛔ 和 `START_POS_XY`（任务出生点）是两个量，别合并 |
| 知道某台机器人是什么（模型 / 出生高度 / 相机 / 脚的 body） | `robots/manifest.py` | 机器人事实的**单一真相源** |
| 知道某个策略怎么用 | ⛔ **不在本仓**（2026-09-02 起）：策略住消费方的发布架，`contract.json` + `release.yaml` | 本仓只放场景与本体 |
| 换 README 里的配图 | `scenes/<scene>/shots.py` 的固定机位，重跑 `tools/render_residences.py` | 图不许手工截，机位是代码 |
| 加或改家具几何 | `scenes/furniture.py` | 家具零件的生成函数都在这 |
| 改贴图 | `tools/make_textures.py` | 贴图是生成物，不是素材库 |
| 加一张新贴图 | 放 `textures/`，**做成正方形** | ⛔ 贴到基本体上的必须是 `type="cube"`（2d 在竖直面上会被沿局部 Z 拖成条纹）；而 cube 要求 PNG 是 gridsize 的整数倍，非方形会**编译期报错**。生成器按图片实际尺寸自动判，不用手写名单 |
| ⛔ 给家具穿真网格外衣 / 加装饰资产 | `decor/manifest.py` 登记 → `python -m decor.fetch` → **`python -m decor.calibrate`** → layout 里改用 `F.mesh_piece(...)` | 网格是**外衣**，碰撞真相仍是原来的盒子；漏跑 calibrate 网格会摆偏、被射线自检判红（见红线一节） |
| 改 apt 的窗外景色（天空 / 建筑群 / 航拍） | `tools/make_view.py`（`--sky` / `--nyc` / `--naip`），产物落 `textures/house3/` 与 `scenes/environments/nyc_massing.py` | ⛔ 天空盒六面到世界方向的对应是**实测**出来的、而且全是反的，改之前先跑 `--calib` |
| 加厨房电器 | `decor/robocasa.py` 里的 `FIXTURES` 换型号，`--list` 看有哪些 | ⛔ 不能直接 `<include>` 那份 MJCF：它会**撞 body 名**（每件电器根 body 都叫 `object`）、用 `<option>` 静默覆盖积分器设置、撞 `<default>` 类名。⚠️ 但"`nu`/`nq`/`nv` 一变就坏"这半句**实测不成立**——消费方是按关节名与传动目标建映射的（apt 加了 184 个碰撞 geom，`nu` 仍是 29） |
| 看版本改了什么 | [`CHANGELOG.md`](CHANGELOG.md) | 本仓已公开、有外部消费方，CHANGELOG 是写给使用者的 |

## 目录地图

| 路径 | 装什么 |
|---|---|
| `scenes/manifest.py` | **有哪些地方**（与 `robots/manifest.py` 成对：那边是有哪些身体）。两者正交，交叉组合生成 |
| `scenes/<场景>/layout.py` | **那个地方的唯一布局定义**：房间矩形、门窗洞、家具摆位、出生点；多层场景另有楼层与楼梯 |
| `tools/check_scene.py` | 场景自检：能不能被 MuJoCo 加载、**整条上楼路线走不走得通**、四个接头闭不闭合、门够不够宽、⭐ **每间屋机器人走不走得进去** |
| `tools/walkthrough.py` | 第一人称漫游（WASD + 鼠标），用来人眼验收；`--selftest` 无窗口自测 |
| `scenes/furniture.py` | 家具/零件的几何生成函数（所有场景共用） |
| `tools/make_house.py` | 布局 → MJCF 场景生成器（**一个「场景 × 机器人」组合一份文件**） |
| `tools/make_textures.py` · `tools/make_docs_images.py` | 贴图生成 · README 配图渲染（机位写在代码里） |
| `tools/make_view.py` | **apt 的窗景**：`--sky --sky-phase` 天空六面（分时段）· `--nyc` 2716 栋真实曼哈顿建筑 · `--naip` 中央公园航拍 · `--calib` 天空盒定向标定 |
| `tools/make_time_stills.py` · `scenes/apply_time_preset.py` | **apt 的四时段**：前者出 `T-*.png` 静帧并给预设把门（亮度单调下降）；后者是「灯怎么打」的唯一应用逻辑（运行期写字段，产物不变） |
| `tools/fetch_assets.py` | 下载 CC0 室内材质（ambientCG），带 SHA-256 记账与 `--verify` |
| `decor/` | **真家具网格管线**：`manifest.py` 登记表 + 可执行许可白名单、`fetch.py` 下载转换、`convert.py` glTF→OBJ、`calibrate.py` ⛔ 实测重心、`robocasa.py` 厨房电器移植器、⭐ `hulls.py` **CoACD 凸分解出真碰撞体**、`lock.py` 只读访问器（stdlib，生成器 import 它）。⛔ `decor/assets/` 的字节 gitignore，永不入库（凸块也一样） |
| `scenes/apply_pose.py` | ⭐ 把 layout 的 `SIT_POSES`（**按关节名**声明）装到机器人身上并**推物理到稳态**。产物里没有关键帧、也不该有——`make_house.py` 有意不 import mujoco |
| `scenes/environments/nyc_massing.py` | 由 `make_view.py --nyc` 生成的建筑体量表（**入库**，因为数据源无 share-alike） |
| `build/<场景>-<机器人>.xml` | **产物**（入库的交付物，不是构建缓存）：完整可跑场景，含屋外景色 + `<include>` 进来的那台机器人。⛔ 里面的相对路径按"住在仓根下恰好一层"算死了，别把 `build/` 挪走 |
| `robots/manifest.py` | 机器人清单与事实源；`robots/g1/`、`robots/go2/` 是模型资产 |
| `textures/` · `docs/` | 生成出来的贴图 · 配图与文档。⚠️ apt 的贴图住 `textures/house3/`、材质名带 `h3_` 前缀 —— 那是这个场景的**资产命名空间**，沿用它最早的名字，有意不跟着 key 改 |

## 怎么跑起来

环境和依赖通过 NERV 托管构建准备，保存在 `NERV_HOME`；不要在源码中创建 `.venv`，不要借用其他项目环境。
将 `NERV_PYTHON` 设为托管构建记录中的验证解释器路径，再执行下面的命令。
需要新增依赖时修改对应锁文件并重新构建，不直接修改已安装的不可变环境。

```bash
"$NERV_PYTHON" -m mujoco.viewer --mjcf=build/house-g1.xml    # 三层山坡豪宅（人形那份）
"$NERV_PYTHON" -m mujoco.viewer --mjcf=build/apt-g1.xml   # 62 层俯瞰中央公园（人形那份）

"$NERV_PYTHON" tools/make_textures.py        # 改过贴图才需要
"$NERV_PYTHON" tools/make_house.py                       # 全场景 × 全机器人
"$NERV_PYTHON" tools/make_house.py --scene house --robot g1
"$NERV_PYTHON" tools/check_scene.py                      # ⭐ 生成之后必跑
"$NERV_PYTHON" tools/walkthrough.py --scene house       # 自己走进去看（--selftest = 无窗口自测）
"$NERV_PYTHON" tools/render_residences.py --scene house    # 重出 README 配图
"$NERV_PYTHON" tools/make_time_stills.py --scene apt         # 四时段静帧（同时是验收门）
```

apt 的贴图与 2716 栋楼**已入库**，clone 下来直接能编译；下面这些只在想改它们时才跑。
⚠️ **家具网格是例外**：字节永不入库，裸 clone 上 apt 的家具是素盒子，直到你拉下来。

```bash
# Asset conversion requires trimesh and fast-simplification in the managed tool lock; generators must not import them.

"$NERV_PYTHON" tools/fetch_assets.py            # CC0 室内材质
"$NERV_PYTHON" tools/make_view.py --all         # 天空六面 · 公园航拍 · 2716 栋楼
"$NERV_PYTHON" -m decor.fetch             # 家具网格（Poly Haven CC0 + Objaverse CC-BY，逐件核许可）
"$NERV_PYTHON" -m decor.robocasa          # 厨房电器（RoboCasa，CC-BY-4.0）
"$NERV_PYTHON" -m decor.calibrate         # ⛔ 上面两条只要跑过，这条必跑（见红线）
```

**要让机器人真走起来**：策略不在本仓。消费方 NERV从自己的策略发布架拿 `policy.onnx`，
严格照同目录 `contract.json` 拼观测、按 `release.yaml` 里的力矩模式发力矩；场景与本体则通过
环境变量（如 `ALICE_HOUSE_ROOT`）指到本仓，不写死路径。

## 红线（改之前必看）

### ⛔ 几何不手写

`<场景>-<机器人>.xml` 是**产物**，不许手改。改屋子只改对应的 `scenes/<场景>/layout.py`
再重跑 `make_house.py`。改完跑 `check_scene.py`——它查的是产物，不是你在布局里的声明。
手改产物的下场：下一次重跑就被覆盖，而且场景与消费方的坐标真相源从此分叉。

README 配图由 `scenes/<scene>/shots.py` 固定机位与原生渲染工具生成，改场景后同步重出。

### ⛔ 单一真相源，谁也别抄谁

| 事实 | 住哪儿 | 别在哪儿重复 |
|---|---|---|
| 房间矩形 / 门窗 / 家具 / 出生点 | `scenes/<场景>/layout.py` | 别写进产物 xml |
| 有哪些场景、产物叫什么名字 | `scenes/manifest.py` | 消费方也调它的 `scene_filename()`，⛔ 两边别各拼各的 |
| 机器人是什么（模型/出生高度/相机/脚的 body） | `robots/manifest.py` | 别写进消费方的代码 |
| 关节顺序 / 增益 / 观测格式 / 控制周期 / 力矩模式 | 消费方发布架里各策略的 `contract.json` + `release.yaml` | **别抄进 manifest**——本仓不存策略 |

### ⛔ 力矩模式跟着策略走，不在本仓

Go2 是显式 PD（部署器自己算 `−kd·qd`、模型阻尼清零），G1 是隐式 PD
（`kd` 写进 `dof_damping`、力矩只发 `kp` 那项）。这是**训练侧的事实**，2026-09-02 起随策略
住在消费方发布架的 `release.yaml`（`pd_mode`）里；凭印象填会让机器人在部署里 1 秒内倒。
⚠️ `tools/make_docs_images.py` 的坐姿沉降需要一份契约，用 `ALICE_HOUSE_CONTRACT_JSON` 指过去。

### ⛔ 第三方资产的许可不许动

`robots/go2/` 与 `robots/g1/` 来自 MuJoCo Menagerie（BSD-3-Clause）。
许可文件、来源说明（`G1_MODEL_UPSTREAM.md`）必须随资产一起留在仓里。
G1 是用 `import_from_menagerie.py` 导入的——**改上游模型走那个脚本**，别手改 `g1.xml`。

⛔ **装饰网格的字节一律不入库。** `decor/manifest.py` 里的许可白名单是**可执行代码**：
上游许可不在白名单里，`decor/fetch.py` 直接拒绝写入，不是打个警告了事。
⚠️ Objaverse 的许可**不是一律 CC-BY**（调研时第二个沙发就撞上 `by-nc`），
而且 **Sketchfab 的 search 接口返回的 license 是 `None`**——必须逐个查
`api.sketchfab.com/v3/models/<uid>` 拿真 slug。加资产时别跳过这一步。

⛔ **建筑数据别改用 OpenStreetMap。** 覆盖率相当，但把派生出来的坐标表提交进 MIT 仓
构成 ODbL 的「派生数据库」，share-alike 会附着到 `scenes/environments/nyc_massing.py` 上。
现用的 NYC Open Data 走 Local Law 11 of 2012，**没有 share-alike**。

### ⛔ 装饰网格是外衣，不许碰碰撞

带装饰外衣的静态家具必须保留碰撞约束：
**网格必须装进它所装饰的盒子或已校验凸块**，避免装饰改变导航射线。
交互家具的网格、原生关节和碰撞必须跟随同一身体树；门、抽屉与浴缸不得用整盒封住内腔。
`check_decor_ray_invariance` 强制这一条——**它判不过就不许放行**。

- ⛔ **`mj_ray` 不看 `contype`**。「纯视觉」对物理成立、对射线不成立，
  而消费方的雷达和导航探测走的都是 `mj_ray`。
- ⛔ **隐藏碰撞盒只能用 `group`（本仓用 4，见下表），绝不能把 rgba 的 alpha 设成 0**——
  实测 alpha=0 会让 `mj_ray` **跳过**这个 geom，碰撞盒被悄悄挖空，而编译不报错。
- ⛔⛔ **geom 分组是本仓与消费方共用的一张表，房子这边只准用 0 / 1 / 4 / 5**：

  | 组 | 归谁 | 画不画 |
  |----|------|--------|
  | 0 | 房子可见部分（墙 / 地板 / 门窗框 / 玻璃 / 裸家具 / 装饰网格） | 画 |
  | 1 | 天花板（各场景 layout 的 `CEILING_GROUP`） | 画 |
  | **2 / 3** | ⛔ **机器人**的视觉 / 碰撞网格（MuJoCo Menagerie 惯例）—— 房子不许占 | 2 画、3 不画 |
  | 4 | 房子的隐身碰撞盒（`make_house.HIDDEN_BOX_GROUP`） | 不画 |
  | 5 | 预留 | 不画 |

  `group` 在 MuJoCo 里本来只管**画不画**，但消费方（NERV 的 MuJoCo 世界）还得靠它把
  「机器人自己」和「房子」分开——它的激光测距要滤掉打在自己身上的射线，而 `mj_ray` 的过滤接口
  **只吃一个 6 位分组掩码**，没法按 geom 或 body 子树过滤。占了 2 或 3，消费方的自检会**当场拒绝启动**。
  ⛔ 硬上界 **≤ 5**：分组掩码固定 6 个槽，≥6 会被静默丢掉，那些碰撞盒对激光就成了透明的——
  和 alpha=0 是同一类坑，但连报错都没有。
- ⛔ **网格探出盒子时，把盒子改大没有用**：包含性缩放会把网格按比例一起撑大，
  超出量原封不动。**也不要去拧缩放系数**——那只是把问题挪到下一件资产。
  正确的排查顺序是照着两道闸门走：
  1. `check_lock_reconciles` 红 → lock 里的包围盒本身就错了，重跑 `python -m decor.calibrate`；
  2. `check_decor_inside_box` 红 → 缩放或摆位错了，去看 `make_house` 的
     `_asset_span()`（跨度算对没有）和 `_decor_geoms()`（偏移加了几遍）。
- ⚠️ **碰撞盒的比例要贴近网格自己的比例。** 缩放是均匀的、按三轴最紧的一比取值，
  盒子哪一维偏瘦整件就照那一维缩。（实测：条案网格 2.44×0.52×0.68 塞进
  1.40×0.38×0.84 的盒子，只剩 57%，盒子里空一大截。）
- ⚠️ **只有 `contype=0` 且 `conaffinity=0` 时 MuJoCo 才完全跳过 qhull**——
  任何一个非零都会为每张网格建凸包。这一对属性是整件事便宜的唯一原因。

### 提交纪律

- 本仓是公开作品集，**commit 不带 `Co-Authored-By`**；push 由作者发话。
- 显式 `git add`，别 `git add -A`（工作区里有不入库的本地笔记）。
- 目录一动，所有 `..` 相对路径重新数一遍。
  （2026-07-26 真踩过：场景目录扁平化后 `make_docs_images.py` 的输出路径还是 `../docs/images`，
  配图被写到仓库外面去了，脚本照常打印"完成"、README 的图一张没更新。）

---

## 上游共享规范（版本锚点）

本仓继承 `agent-rules` 的共享规范，**固定在 release tag，不指向 `main`**：

- `agent-rules` version: **`v0.4.0`**
- machine entry: [agent-rules/AGENTS.md](https://github.com/jeffliulab/agent-rules/blob/v0.4.0/AGENTS.md)
- 检索索引（会话开始加载一次）: [`_skeleton.md`](https://github.com/jeffliulab/agent-rules/blob/v0.4.0/_skeleton.md)

读法：先读本文件（项目级覆盖）→ 再按上游 machine entry 的协议加载 `_skeleton.md`、**按需**取节点
（别批量预载，≤5 个）→ 上游读完之后**本仓规则优先**。与本仓相关的上游节点：`global`、
`workflows.git`、`workflows.github`（本仓是公开仓）、`principles.engineering`。
⚠️ 本仓**不是** ROS 2 项目，也不是训练项目，`stacks.robotics` / `stacks.python-ml`
只在真的动到策略训练时才需要。升级 = 改上面那个 tag，然后拿新版本校一遍本仓。

### 与上游规范的偏离（明确登记）

| 上游规则 | 本仓怎么做 | 为什么 |
|---|---|---|
| 根目录必备 `.env.example` | **不设** | 本仓是纯资产库，没有任何运行期环境变量。放一个空文件是仪式，不是规范。 |
| pre-1.0 走 rapid-versioning 三件套 | **用 `CHANGELOG.md`**（Keep a Changelog） | 本仓已公开、有外部消费方，CHANGELOG 是写给使用者看的；三件套是写给自己看的。规范允许就近覆盖。 |
| `stacks/python-ml.md` 的训练目录约束 | 不适用 | 本仓只存场景和机器人本体，策略及契约在 nerv-policies。 |

---

本地工作副本里若有同目录 `CLAUDE.md`，请一并阅读——那是作者的内部开发笔记，有意不入库。

## Multi-arm tabletop workbench (2026-11-27; consolidated from SO-101 presets)

- `scenes/tabletop_workbench/config.json` (`schema_version: 2`) owns per-robot profiles (`robots.<body_name>`), bench sizes (`compact`/`standard`/`large`), tabletop presets (`pick-place`, `sort-snacks`, `hanoi-five`, `empty`), runtime settings, and qualification parameters; `objects.json` owns replaceable rigid/flex materials.
- Run `tools/make_workbench.py --all` to regenerate `build/tabletop-workbench-so101.{xml,json}`, `tabletop-workbench/world.yaml`, and `tabletop-workbench/guidance.md`. Do not hand-edit those outputs. The three legacy single-preset directories (`so101-pick-place`, `so101-sort-snacks`, `so101-hanoi-five`) are retired.
- `tools/check_workbench.py` checks robot upstream SHA-256 hashes, prebuilt default arena, and dynamically builds & qualifies all 4 presets and 3 bench sizes (settling and endpoint position reach). Position reach is not a collision-free path, grasp, or task demonstration.
- `robots/so101/` is pinned unmodified Menagerie content, with Apache 2.0 license and `UPSTREAM.json`. Change the generated copy rather than vendored bytes.
- `scenes/tabletop_workbench/evaluate.py` is offline/operator measurement. Never insert its object coordinates or scores into agent observations. No manipulation policy is shipped here.

## 补充工作约定与本机说明（原 CLAUDE.md 并入，2026-11-22）

### 当前开发入口（2026-10-29）

资产仓库在 NERV 中的检出目录已统一为 `nerv-assets/`，远端为 `Yanshi-Robotics/nerv-assets`。
开发与验证使用 NERV 托管构建记录中的解释器，环境和依赖位于 `NERV_HOME`。
不要按下方历史记录借用课程、Isaac Lab 或其他项目环境，也不要在源码内创建虚拟环境。
源码、安装包和外部注册目录统一为 `nerv-assets/`；旧 `worlds/` 格式不兼容，需重新安装。

### 历史本机事实（不作为当前环境入口）

- **通用方法位置**：`~/0000-百工大厦/AGENT-RULES/README.md`。项目专有方法仍以本仓文档为准。
- **本仓没有专属 python 环境**（2026-08-05 实扫更正：旧说法"仓内 `.venv/`"已不成立，那个目录不存在；
  `miniforge3/envs/alice` 装的是 fastapi + huggingface_hub，**不是这个仓的**）。直接借现成的：

  | 环境 | mujoco | 别的 | 什么时候用它 |
  |---|---|---|---|
  | ⭐ `~/miniforge3/envs/isaaclab/bin/python` | 3.10.0 | glfw / **trimesh 4.5.1** / numpy / PIL | **默认用这个**——唯一同时有 mujoco 和 trimesh 的，转外部网格资产要 trimesh |
  | `~/0001-Yanshi-Group/2080-Jeff-Liu-Lab/2081-Robotics/ANIMA-PROJECTS/anima-zero/world/sim-house-nav/.venv/bin/python` | 3.10.0 | glfw / numpy / PIL | 想按**消费方实际环境**验一遍时用（⚠️ 路径 2026-08-20 第三次更新；⛔ 该 venv 08-19 搬迁时被删、至今未重建，用前先建） |

  两个都实测能编译本仓产物。生成脚本本身只需要 `mujoco numpy pillow`（`walkthrough.py` 另需 `glfw`，
  AGENTS.md 的安装行漏写了它）。

- ⭐ **`decor/hulls.py`（CoACD 凸分解）要用 `~/miniforge3/envs/infinigen/bin/python`**
  ——本机只有那个环境装了 `coacd`（1.0.11）与 `trimesh` 3.22.5，`isaaclab` 那个**没装 coacd**。
  ⛔ 这条是**本机事实，故意不写进公开的 `hulls.py`**：那份文件只说「`pip install coacd trimesh`」，
  因为环境名对外部 clone 的人毫无意义（2026-08-22 push 前扫出来并改掉的）。
  ⚠️ 那个 env 里的 `infinigen` 包本身是**坏的**（editable 指向已删除的
  `2026-summer-career-projects/…`），但我们只用它的 coacd/trimesh，不 import infinigen，所以无妨。
- `__pycache__/` 是本地产物，已 gitignore（⚠️ `preview/`/`output/` 两条 2026-08-08 已删，仓里根本没这两个目录）。

### 不入库清单（提交前核一遍 `git status`）

- `.claude/`（已弃用）
- `.venv/`、`__pycache__/`、`*.pyc`（⚠️ `preview/`/`output/` 两条 2026-08-08 已从 .gitignore 删除：仓里根本没有这两个目录，而 `output/` 那条还和它自己的注释反着说）
- ⛔ **`build/` 不在此列**：里面的产物是**入库的交付物**，.gitignore 里显式反选过

### 消费方联动（改了这里要想到那边）

- **anima-zero 的 `sim-house-nav` 世界**是主要消费方：它经 `HOUSENAV_ASSETS_ROOT` 挂到本仓，
  读 **`build/<场景>-<机器人>.xml`**（2026-08-08 起；`house-<机器人>.xml` 是两代之前的名字）
  + `robots/manifest.py` + `policies/*/contract.json`。
  ⭐ 它拿路径的唯一方式是 `os.path.join(ASSETS_ROOT, scenes().scene_filename(...))`，
  所以 v0.10 把产物挪进 `build/` 时**那边一个字都没改**（三个 key 各实测过一次）。
  ⚠️ 但它 `scene_assets.py:113` 的报错文案还写着老的 `python make_house.py`（现在是
  `python tools/make_house.py`）——只是字符串，等下次有跨仓授权时顺手改。
  改布局 / 改机器人清单 / 换策略之后，那边的导航行为会跟着变——换装策略时顺手在那边实测一次。
- **unitree-g1-locomotion** 是策略的来源仓：`policies/` 里的 ONNX 与契约都是从那边导出来的，
  本仓不训练。策略换装时，契约若与旧版观测布局逐位相同，可以不重导，但要把依据写进契约的
  `layout_carryover` 字段，`generated_utc` 不许谎报。
- G1 策略当前带**线速度死区**：命令只能取 0 或 ≥0.2，(0, 0.2] 策略没见过；屋内闭环转身用
  `turn_vx = 0.0`（旧策略当年要带 0.3 m/s 才转得动）。

### 踩坑留痕

- 2026-07-26 场景目录扁平化后，`make_docs_images.py` 的输出路径还是 `../docs/images`，
  配图被写到仓库外面，脚本照常打印「完成」、README 的图一张没更新。
  **教训**：目录一动，所有 `..` 相对路径重新数一遍；"脚本没报错"不等于"产物到位"。
- 2026-07-28 玄关地板过曝，修法是走源码重生成（新 marble_greige 纹理 + 低光泽地面材质），
  不是手改产物。

### 2026-08-06 apt1（当时叫 house3，v0.8）这一轮

**环境**：默认 `~/miniforge3/envs/isaaclab/bin/python`（mujoco 3.10 + trimesh 4.5.1）。
本轮另装了 `fast-simplification`（减面用，MIT，只依赖 numpy）。

- ⛔⛔ **在「网格探出碰撞盒」上白转了六轮**，因为我一直去**放大碰撞盒**。
  没用——`_fit_scale` 会把网格按比例一起撑大，超出量原封不动。
  当时判定的三条根因：
  ① MuJoCo 按**重心**把 mesh 顶点平移到原点，而管线记的是**包围盒中心**（实测最大差 312 cm）；
  ② lock 里的包围盒取自导出**之前**的 trimesh 对象，和落盘的 OBJ 差最多 14%；
  ③ 多部件资产往往**偏心**，按"关于原点对称"摆就会探出一侧。
  → 新写 `decor/calibrate.py`，从编译出来的探针模型读 `m.mesh_pos` 与真实顶点，把三样都写回 lock。
  **教训：连续几轮同一个症状没收敛，说明修的不是根因，该停下来量而不是继续调参。**

  > ⛔⛔ **2026-08-07 追记：上面第 ① 条只对了一半，而且由它推出的修法是错的。**
  > 这是同一个教训的第二层——**当时以为"停下来量"已经量到底了，其实没有。**
  >
  > - MuJoCo 编译 `<mesh>` 时**不只平移到重心，还会把顶点旋转到惯性主轴系**（量在 `mesh_quat`）。
  >   calibrate 只把 `mesh_pos` 加了回去、漏了旋转，于是写进 lock 的包围盒是"轴被置换过"的。
  >   **这才是网格被缩小的真因**，而且它一直藏在"看着挺对"的 48 项绿灯后面整整一版。
  > - 更要命的是由 ① 推出的那句"生成器摆位时改用重心"：**MuJoCo 自己就把这个重定位量补偿掉了**
  >   （抄进 `geom_pos`/`geom_quat`，实测世界 bbox 与文件 bbox 逐位相同）。再加一次 = 双重施加，
  >   多部件资产的每个部件往外飞自己的重心那么远。**这才是条案和床头柜被判红的真因**，
  >   跟"网格不闭合"毫无关系——两件都在 0.9 复活了，一行 Blender 都没动。
  >
  > **为什么这一层当时没量出来**：手上没有任何一个数能证伪它。
  > lock 里记着 `size`，也记着每个部件的 `offset±half`，但**从来没有人把这两个数摆在一起对过账**——
  > 一对账，20 件里 15 件对不上，最大差 176 cm。现在 `check_lock_reconciles` 就是干这个的。
  > **教训（比上一条更深一层）：一个量如果在两个地方各存了一份，就必须有一道闸门逼它们对账；
  > 没有对账的冗余数据不是冗余，是一个等着爆的雷。**
- ⛔ **真家具差点白做**：碰撞盒不透明，网格缩在里面被整个盖住。**48 项自检全绿、渲染不报错**，
  只有看图才发现"上了真家具还是一堆白盒子"。
  而修法只能是丢进一个不画的 `group`——实测把 rgba 的 alpha 设成 0 会让 **`mj_ray` 直接跳过这个 geom**，
  碰撞盒被悄悄挖空。是射线不变性自检当场抓到的。
  > ⛔ **2026-08-08 追记：当时挑的组号 3 是错的，这是同一个坑的第二层。**
  > 3 是 **MuJoCo Menagerie 给机器人碰撞网格用的**组号。消费方（sim-house-nav）
  > 的激光测距要滤掉打在自己身上的射线，而 `mj_ray` 只能按 6 位分组掩码过滤、
  > 没法按 body 子树过滤——所以它只好认「2/3 = 机器人自己」。
  > apt1 的 31 个隐身盒占了 3，于是它会把沙发餐桌全当成自己的身体滤掉。
  > **世界启动时的自检抓到了这次撞车并拒绝启动**（响亮失败，不是静默错读数）。
  > 已改成 4（`make_house.HIDDEN_BOX_GROUP`），分组归属表写进了 `AGENTS.md`。
  > **教训：一个数字如果同时被两个仓赋予了不同语义，迟早撞——要么别共用，要么把约定写下来。**
- ⚠️ **我自己写的临时审计脚本两次给出错误结论**：第一次拿 `geom_rbound`（包围球）去比
  box 半长，造出 24 个假阳性；第二次读 `m.mesh_vert` 时把 `<mesh scale>` 的语义搞错了。
  **判据始终以 `check_scene.py` 为准**，别信当场写的一次性度量。
- ⚠️ `_fit_EPS` 现在是 **0.88**（不是 0.9999）。这个余量看着大，但三部分都是实测逼出来的：
  XML 里 `%g` 只写 6 位有效数字的截断、标定后的残差、带 yaw 的件按"旋转后 AABB"估外廓时的低估
  （餐椅转 −90° 后实际横跨 25.8 cm、估的是 23.0 cm）。
  > ⚠️ **2026-08-07：三条依据里只剩第一条成立，而且它是 µm 级的。** 第二条是上面那个双重施加，
  > 第三条数学上不可能低估（`ex|cos|+ey|sin|` 是旋转 AABB 的上界）。`_FIT_EPS` 已改成 **0.99**，
  > 定标办法是"设成 1.0 重新生成，量每张网格顶点的超出量"——实测最坏 +4.84 µm。
- **撤下的两件**：条案（`modern_wooden_cabinet`）与床头柜（@elba `Tumb Astrid`）退回成盒子——
  多部件残差叠加，余量收到 0.78 仍有一组探出。要复活得先在 Blender 里合成闭合网格再重拓。
  > ✅ **2026-08-07 两件都已复活，Blender 一行没动**——判红的真因是双重施加重心（见上）。
  > 条案还一口气用在了三处（客厅 / 餐厅 / 玄关），把那三个"长得一模一样的棕盒子"换掉了。
- **RoboCasa 电器**走的是 `decor/robocasa.py`：只取视觉网格，不引入任何 joint/actuator/option。
  验收判据是 **`nu=29 nq=36 nv=35` 与 house1 逐位相同**。
- ⚠️ **临时图片拷贝版本/ 只放工作区根**（`2026-summer-career-projects/`）。
  本轮一度在仓内也建了一份，41 张扁平文件、未 gitignore、以未跟踪状态挂着。已删，
  并在 `.gitignore` 加了这一行防复发。

### 待定问题（正本在 `/home/jeff/0001-Yanshi-Group/2070-偃师造物/2077-Yanshi-Robotics/待办事项.md`）

⛔ 这里只留索引，**别抄第二份**。
⚠️ 那份账本 2026-08-06 由三份合并而来，旧路径 `小活和工程债.md` 已不存在。

- ~~撤下的条案与床头柜~~ ✅ **2026-08-07 已解决**（真因是双重施加重心，Blender 一行没动）
- 餐椅逆光成黑剪影（等 Jeff 定换不换浅色）—— ⚠️ 条案换真网格后同样偏暗，可以一起看
- RoboCasa 电器丢了铰接（门和抽屉打不开）
- Infinigen 全屋升级备选
- ⭐ **新增**：`docs/house4-设计草案.md`（62–63 层复式 + 室外泳池）已起草，未开工，
  开工前有三件事要 Jeff 拍板，写在那份草案的第五节。

### ⚠️ 2026-08-07 发现：工作区重组把 anima-zero 的 sim-house-nav 弄坏了

`embodied/` 那层没了，本仓 2026-08-15 起住 `2077-Yanshi-Robotics/open-source-projects/alice-house/`，
⭐ 2026-08-19 两轮重组后现址 `~/0001-Yanshi-Group/2080-Jeff-Liu-Lab/2081-Robotics/ROBOT-LEARNING-PROJECTS/alice-house/`
（⭐ 那轮 `alice-project/` 整个取消——本仓是**公开场景资产库**，跟仿人机器人 Lilith 没关系，
只是历史上被 "alice" 这个名字捆住；Lilith 那条线归 `SUB_PROJECTS/lilith-project/`），
而 anima-zero 搬到了 `anima-project/anima-zero/`。
但 `anima-zero/world/sim-house-nav/config.py:37-39` 是按「anima-zero 仓的**兄弟位置**」
找本仓的（`dirname × 4 + "alice-house"`），现在算出 `anima-project/alice-house` —— **不存在**。

→ :8112 那个世界起不来。修法两条（显式设 `HOUSENAV_ASSETS_ROOT`，或把两仓搬回兄弟位置），
**要 Jeff 拍板**，不在本仓范围内。
⚠️ 工作区根与全局 `~/.claude` 的目录地图都还写着 `embodied/`，已全面过时。

### 2026-08-08 v0.10 重组：现在的目录长什么样

仓根只剩 6 份 md/LICENSE + .gitignore
build/    产物（入库交付物）；⛔ 里面的 ../ 层数按"仓根下恰好一层"算死了
tools/    7 个入口脚本，一律 `python tools/<名字>.py`
scenes/   manifest.py + furniture.py + apt1/ house1/ house2/
robots/ policies/ decor/ textures/ docs/    原地未动

**几条本机排查时用得上的**：

- 跑任何脚本都从**仓根**跑：`~/miniforge3/envs/isaaclab/bin/python tools/check_scene.py`。
- ⛔ 一条便宜的总闸门：`ls tools/ | grep -v '\.py$'` 必须为空 ——
  所有"落点写错"的错误都会在 `tools/` 下长出一个目录。
- ⚠️ `textures/house3/` 与 `h3_` 前缀**有意保留**（apt1 的资产命名空间），别顺手改。
  ⛔ 尤其别为改名重跑 `make_view.py --nyc`：那会去联网抓 NYC Open Data，
  2716 栋楼的坐标可能全变——那就不是改名，是换内容。
- ⚠️ 每次 `git mv` 目录之前先清 `__pycache__`：`git mv` 底层是 `mv`，会把 untracked 的
  缓存目录一起搬过去。
- ⛔ **裸环境（没有 `decor/assets/` 字节）绝不重跑 `tools/make_house.py` 然后提交**：
  `_decor_items()` 会静默跳过全部装饰，而 `check_scene` 对缺字节是"跳过"语义、照样全绿。
  判据：`grep -c 'dm_' build/apt1-g1.xml` 必须非零（本机现在是 154）。

### SO-101 workbench, 2026-10-20

Use `scenes/tabletop_workbench/README.md` for the independent manipulation generator, catalogue and qualification commands. Preserve the pinned robot bytes/license. Flexible parameters are uncalibrated, not measured snack packaging. Public preview images live in `assets/so101/`; private NERV study/evidence remains in the parent ignored docs tree. No new robot task policy is included.
