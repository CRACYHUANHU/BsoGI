# 开放世界寻路 / 高程 / 定位 调研（NAVIGATION）

> 调研：researcher（task-1）｜日期：2026-12-15｜目标：给 BsoGI 的「纯视觉、不改游戏」自动化提供可行的大世界导航方案；同时为 home 调研提供地图/道路数据的参考。
>
> 取材：GitHub 四个开源项目（longer-sausage/ok-ap、1848639272/AzurAssistant、xeKapw/AzurPromilia-AutoPilot、X-Zero-L/AzurPromiliaCopilot）的**文件树、README、关键源码与地图数据**（未克隆整库）。网络不稳，数据用 GitHub Contents API + jsDelivr 镜像抓取；B 站搜索 API 412，未用于本文件。
>
> 注：本文件是「寻路/高程/定位」专题；家园界面与自动化步骤见 [HOME.md](HOME.md)。

---

## 0. 结论摘要

1. **没有任何一个纯视觉项目用「屏幕空间导航」解决高低差**。它们全部先把「游戏世界」离线烘焙成 2D 网格/图数据，再在数据上 A*，最后用**小地图/大地图定位**把角色放回这个坐标系里。这是唯一能把 3D 高低差压成可计算问题的路线。
2. 四家的数据路线分两类：
   - **「高程场 + 2D 网格」型（AzurPromilia-AutoPilot，APAP）**：`elevation/<地图>.json`（256×256 高度场，含升降速度）、`nav_2d/nav2d_<地图>.json`（1m 网格，标签：不可走/水/可攀爬崖沿/地面/道路）、`nav_exp/*.apgr`（自研二进制导航图）、`road_2d_lines_*.json`（带高度的道路折线）、`z_cal_pins_*.json`（高度标定点）。A* 同时用 2m 精度网格 + 全量 3D 碰撞体顶高图，并显式处理起跳/下落/升降速度。
   - **「导航网格 + 可走网格 + 道路」型（Copilot；ok-ap / AzurAssistant 更偏路线教学与可走性）**：Copilot 从游戏 navmesh 烘焙 `navmesh.npz`（三角形 + 标签）与 `walk.json`（2m 网格，classes 含 blocked/land/water/obstacle/road/near；生成参数含 `cliff_m`/`jump_m`），A* 跑三角网格 + funnel 拉直，另有 `roads.json`（节点带高度 x,z,alt）与 `objects.json`（灌木/石块等阻挡物）。
3. **路线格式**：ok-ap 用「教学-复现」路线 `RoutePose((x,z), flying, jump, lift)`，只记 xz（高度由飞行/跳跃/升降标记 + 线上反馈处理），并明确支持**镜头俯仰的飞行**与**落地/下马**；Copilot 的路线是 `(x,z)` 米制 + 传送点分段，高度交给地形与飞行求解器。
4. **定位（小地图/画面 → 坐标与朝向）**：
   - 地图底图是游戏自己的大地图纹理（ok-ap `reference.jpg`、Copilot `<plane>.webp`、AzurAssistant `features.bin`）。**小地图是正北朝上的固定尺度**（需游戏设置「小地图锁定方向」，Copilot 会一键校准这个设置），因此可以做「固定尺度模板匹配 / 地形配准」，不必每帧全局搜索。
   - 朝向：ok-ap 用**小地图上的金色箭头**（带尾翼缺口与小白点）匹配 0–360° 模板，另用**视野锥边缘**判镜头朝向（`minimap_heading(frame, camera=True)`）；大地图上定位玩家用金色箭头 `player_arrow`。Copilot 用地图上的箭头 + 视野锥。
   - 三家的「坐标反推」都依赖一张每个地图一份的「world ↔ pixel」投影（scale / offset / rotation），坐标单位都是米（世界 X/Z），高度（Y）另由高程场给出。
5. **我们这边最现实的起步**：先把**家园（701001）**当「平面」处理（AzurAssistant 就是这么做的：固定主路 + 可走性 + 传送点，不管高度），用 2D 路网 + 小地图定位就能做「走到栗栗花小铺」；开放世界的上下坡/跳跃，第一版用 **elevation 场 + 2D 网格 + 高差代价 + 显式 jump/ledge 边** 即可（task-2 的导航模块已按这个思路落地）。完整 navmesh/飞行求解是 P3 的活。

---

## 1. 四个项目对比

| 项目 | 语言/形态 | 地图数据 | 寻路/高程 | 定位（小地图/大地图） | 朝向 | 备注 |
|---|---|---|---|---|---|---|
| **ok-ap** | Python（ok-script 框架） | `assets/map/<area>/map.json` + `reference.jpg`（8192 底图）；`teleports` 带 pixel 与 world_pos；`scene_size`/`map_offset`/`map_rotation` | **教学-复现路线**：`RoutePose((x,z), flying, jump, lift)`；地面/跳跃/飞行/下马/落地都在 pose 上打标；不做全局 navmesh | `map_location.py`：SIFT 地形配准到大地图（RANSAC 仿射 + 3 自由度精修）+ 金色箭头检测；`route_navigation.py`：小地图局部地形配准（`MinimapLocator`），每次观测做绝对校正 | `minimap_heading()`：金色小箭头多角度模板 IoU + 白点；`camera=True` 时用视野锥两侧亮度差 | 路线是「录一遍再复现」，对视觉要求最高，但对 3D 地形最鲁棒（飞行、跳、落都能录） |
| **AzurAssistant** | C#（.NET） | `assets/navigation/maps.json`（每图：Id/宽高 8192、FeatureFile、LocalMapScale 范围、Teleports）+ `layout.json`（小地图框、传送点、落点）+ `home-roads.json`（点+路径）+ `*-features.bin`、`*-terrain-detail.bin`、`home-walkability.bin` | 家园用**固定道路网 + 可走性**（`HomeRoadNetwork`），沿道路点走（`CoordinateMover`，到点半径 10px 级）；不做高度 | `NavigationRecognizer` + `MiniMap`：小地图模板/特征定位；`MapPosition` 记录坐标；大地图 `MapAssistedTravel`、`MapTeleporter` | 用地图上的玩家箭头/朝向标记（`MapPosition`） | 最「工程化」：地图目录、可走性、传送落地、失败回退都做了；但只覆盖特定场景，把家园当平面 |
| **AzurPromilia-AutoPilot (APAP)** | Python | `elevation/<id>.json`（256×256 高程场）、`nav_2d/nav2d_<id>.json`（1m 网格 + 图例）、`nav_exp/nav_graph_*.apgr`（二进制）、`road_2d_lines_*.json`（带高度折线）、`z_cal_pins_*.json`、`official_tables/map_scale_and_tp.json` | **高程感知 A***：`nav_astar.py`（2m 网格；地面/道路/水域 + 墙距惩罚；全量碰撞体顶高图；跳跃/下落/升降）；`elevation.py` 双线性采样高度；`terrain.py` 缩放/小地图半径/地形高度图 | `minimap_locator.py`；地图投影来自官方表（px_per_meter + map_offset_world） | 小地图/箭头（`minimap_locator` + 视野） | 数据最完整、最接近我们想要的东西；地图/坐标系统是日服/三测数据，**需要重新采集** |
| **AzurPromiliaCopilot (APC)** | Python（Alasio/ALAS 风格） | `assets/map/<plane>/<plane>.json`（纹理/缩放/中心/`minimap_scale`）、`<plane>.webp`、`<plane>.area.png`、`<plane>.feat.png`、`navmesh.npz`、`walk.json`、`walk.png`、`roads.json`、`objects.json`；`bigmap/markers.json` 等 | **游戏导航网格 A***：`navmesh.npz`（三角 + 标签，`funnel` 拉直，`player_links` 含 step/jump/drop/gap/pad）+ `WalkGrid`（2m 网格，classes 含 blocked/land/water/sparse/steep/obstacle/road/near，cliff_m/jump_m/obstacle 类）；`roads.json` 道路图（OFFROAD=2.5 代价）；规划器按传送落点分组 + 最近邻 + 2-opt + 分段；大世界飞行有专门的 3D 求解读（README） | `minimap/minimap.py`：固定尺度遮罩颜色匹配（Tier1，每帧，局部窗）+ 需求时全局边缘匹配（Tier2，半尺度，双帧确认）；`bigmap` 箭头/地标定位 | 小地图+大地图箭头/视野锥；设置「小地图锁定方向」 | 最完整、最现代的可见光自动化；导航数据量最大（1,389 文件）；坐标是 1280×720 世界米制 |

---

## 2. 数据格式样例（字段名 / 结构）

### 2.1 ok-ap：`assets/map/100000/map.json`（区域地图 + 传送点）

```json
{
  "area_id": 100000,
  "scene_id": 100,
  "name": "新芽山谷",
  "art_scene": "unity_forestfield_art",
  "width": 8192,
  "height": 8192,
  "reference_size": [1536, 1536],
  "is_home": false,
  "tiled": true,
  "tile_grid": [8, 8, 1024],
  "map_offset": [11.0, -44.0],
  "map_rotation": 0.0,
  "scene_size": [2100.0, 2100.0],
  "coordinate_origin": "top_left",
  "teleports": [
    {
      "id": 1000001,
      "name": "狼嚎平原·星脉节点",
      "category": "transfer_node",
      "mark_type": 2,
      "mark_type_name": "星脉节点",
      "worldmap_id": 200128,
      "pos_id": 10050,
      "pixel": [3166.32, 6275.93],
      "pixel_int": [3166, 6276],
      "world_pos": [-227.322, 137.31, -602.819],
      "spawn_world_pos": [-220.018, 137.31, -611.864],
      "spawn_pixel": [3194.81, 6311.21],
      "icon": "UI/Icon/MapNode/tex_icon_mapnode_csd.png"
    }
  ]
}
```

**world ↔ pixel 投影公式**（`src/data/game_map.py::MapProjection`，所有 pixel 都是 8192 底图像素）：

```python
scale = width / scene_width                        # 8192 / 2100 ≈ 3.90095 px/m

def world_to_pixel(wx, wz):
    dx, dz = wx - offset_x, wz - offset_z           # offset 来自 map_offset
    a = radians(rotation_deg); c, s = cos(a), sin(a)
    return (width/2  + scale * (c*dx + s*dz),
            height/2 - scale * (c*dz - s*dx))       # 注意 Y 向下

def pixel_to_world(px, py):
    rx, rz = (px - width/2) / scale, (height/2 - py) / scale
    return (offset_x + c*rx - s*rz, offset_z + s*rx + c*rz)
```

- 家园 `701001`：`is_home: true`，`tile_grid [8,8,1024]`，`scene_size [700,700]`，`map_offset [0,0]`，`map_rotation 90`；传送点 `category: home_roadsign`（牧场 / 主宅 / 等 4 处），每个带 `pixel` + `world_pos` + `spawn_*`。
- 用途：给「大地图定位」把屏幕像素换成 `world_pos`，或者反向把目标点画到地图上；`spawn_world_pos` 是传送落地，用于路线起点。

### 2.2 APAP：`assets/map/elevation/felis.json`（高程场）

```json
{
  "schema": 2,
  "map_id": "felis",
  "units_per_meter": 3.2768,
  "climb_speed_mps": 7.6923,
  "descent_speed_mps": 7.6923,
  "fast_drop_speed_mps": 49.11,
  "sample_count": 6220,
  "bounds": [-4096.0, -4096.0, 4096.0, 4096.0],
  "cols": 256,
  "rows": 256,
  "alt_min": 12.6,
  "alt_max": 488.0,
  "grid": [[326.6, 324.2, 319.9, "…"]]
}
```

- `grid[r][c]` 是 256×256 的高度（单位：世界米）。采样见 `src/map/elevation.py`：
  - `fx = (x - xmin) / (xmax - xmin) * (cols - 1)`；`fy = (ymax - y) / (ymax - ymin) * (rows - 1)`（**行方向是反的**：y 越大行号越小）；
  - 双线性插值；`resolve_map_units_per_meter`（新芽 3.900952，弗利斯 3.2768）把 8192 底图像素换成米；`DEFAULT_MINIMAP_SPAN_UNITS = 60m × units_per_meter ≈ 196.6px`（小地图半径实测恒定）。
  - 升降时间：`climb_speed_mps` / `descent_speed_mps` / `fast_drop_speed_mps` 直接进了 A* 的代价（`nav_astar.vertical_seconds_smooth`，另有起飞 `TAKEOFF_BASE_AGL=4.03`、`SMOOTH_ASCEND_MPS≈6.21` 等标定值）。

### 2.3 APAP：`assets/map/nav_2d/nav2d_felis.json`（1m 可走网格）

```json
{
  "map_id": "felis",
  "gw": 2200, "gh": 2200,
  "cell_m": 1.0,
  "xmin": -1100.0, "zmin": -1100.0,
  "scale": 3.2768, "ox": 600.0, "oz": 600.0,
  "legend": {"0": "unwalkable", "1": "water", "2": "climb_ledge", "3": "ground", "4": "road"},
  "cliff_refined": {
    "source": "nav_101.apnav + felis-2d-router-fixed.png",
    "cliff_m": 3.2, "ledge_m": 2.0,
    "cliff_px": 434749, "ledge_px": 74206,
    "road_1m_added_px": 3972
  }
}
```

- 配套 `nav2d_felis.png` 是同一图例的着色图；网格覆盖 **2200m × 2200m**，1m 一格；`xmin/zmin` 是左下（世界米），`scale/ox/oz` 是底图投影参数。
- `climb_ledge`（可攀爬崖沿）与 `unwalkable`（绝壁）分开，是处理「上下坡」的核心标签：**同一块崖壁，有的地方能爬（ledge）、有的是断崖**。A*（`nav_astar.py`）在 2m 网格上还会叠加**全量静态碰撞体的顶高图**，从而区分「头顶有遮挡/要绕」与「脚下可走」。

### 2.4 APAP：其他

- `nav_exp/road_2d_lines_100.json`：`[{"pts": [[x, y, z], …]}]`，每条线是一串带高度的折线（z 为高度），用于把道路按真实坡度接入路线。
- `nav_exp/nav_graph_100.apgr`：二进制（文件头 `APGR`），不可直接读 JSON；配套 `src/map/nav_astar.py` 里的 `load_nav_graph` / `load_apnav_pack` 读取。我们不需要复刻它的格式，**自己的 `bso_gi/navigation` 用 JSON 即可**。
- `z_cal_pins_felis.json`：`{"schema":"z_cal_pins_v1","map_id":"felis","units_per_meter":3.2768,"spacing_m":35.0,"max_local_span_m":0.6,"points":[[x,y,z],…]}`，是 35m 间距的高度标定点（用于校验高程场）。
- `official_tables/map_scale_and_tp.json`：每地图 `{px_per_meter_x, px_per_meter_y, map_offset_world}`，是所有投影的权威来源。

### 2.5 Copilot：`assets/map/100000/walk.json`（2m 可走网格 + 生成参数）

```json
{
  "plane": 100000,
  "scene": 100,
  "cell": 2.0,
  "size": [1050, 1050],
  "origin": [-1039.0, 1006.0],
  "classes": {"0":"blocked","1":"land","2":"water","5":"obstacle","6":"road","7":"near"},
  "generator": {
    "version": 5, "source": "nav_mesh",
    "raster_m": 0.5, "cliff_m": 1.0, "blocked_share": 0.5,
    "clear_m": 1.25, "playable_m": 120.0, "jump_m": 1.5,
    "cliff_side": "high", "body_radius_m": 0.35, "mark_share": 0.25
  },
  "cells": {"cliff": 5154, "collider": 4833, "walked": 4833},
  "nav_mesh": {
    "scene": 100, "art_scene": "unity_forestfield_art",
    "triangles": 348295, "character_radius": 0.5,
    "max_slope": 50, "climb": 0.45,
    "asset": {
      "triangles": 274823, "vertices": 230124, "links": 643689,
      "portal_links": 3951, "links_dropped": 0,
      "player_links": {"step": 8, "jump": 310, "drop": 3328, "gap": 518, "pad": 39},
      "player_links_blocked": 11558, "components": 7225, "component_links": 609
    }
  }
}
```

- `classes` 中的 `steep`（陡坡，代价 2）与 `cliff`（绝壁带，由 `cliff_m` 生成）是高低差的关键；`blocked`/`obstacle` 不允许走；`water` 代价 3；`road` 代价 0.85；走出来的路（learned）代价 0.6。
- `player_links` 的 `step/jump/drop/gap/pad` 是**游戏 navmesh 里玩家可用的「跨层连接」**（台阶/跳跃/下落/间隙/弹跳台），共 310 个 jump、3328 个 drop。A* 会按类型加额外代价（跳跃耗时、失败风险）。这是「上下坡/跳跃」最直接的数据化表达。
- `navmesh.npz`：三角网格（`vertices`、`triangles`、`tags`）；`navmesh.py` 在三角网格上 A*，再用 **funnel（string pulling）** 拉直；网格不覆盖的地方退回 `WalkGrid` 的 A*；不认识的阻挡物（灌木、矿、卡点）由 `objects.json` 补。
- `roads.json`：`{"plane":100000,"nodes":[[x,z,alt],…],"edges":…}`，节点带高度；`OFFROAD=2.5`：绕路时优先走道路，因为「直线走 34 次随机测试只有 8 次到达」。
- `100000.json`：地图元数据，字段与定位直接相关：

```json
{
  "plane": 100000, "name": "新芽山谷", "scene": 100,
  "texture": {"size":[8192,8192], "px_per_m":3.900952381, "map_offset":[11.0,-44.0],
              "scene_size":[2100.0,2100.0], "rotation":0.0},
  "minimap_scale": 0.368,
  "image": {"file":"100000.webp","size":[2934,3014],"px_per_m":1.435714286,
            "centre":[11.0,-44.0],"centre_px":[1429.5,1507.5],"sha256":"…"},
  "feat": {"file":"100000.feat.png","size":[1467,1507],"scale":0.5,"sha256":"…"},
  "area": {"file":"100000.area.png","size":[1467,1507],"scale":0.5,"sha256":"…"}
}
```

- `texture` 是 8192 官方大地图纹理的投影（`px_per_m` + `map_offset` + `rotation`）；`image` 是用来做小地图匹配的底图（2934×3014，`px_per_m 1.4357`，中心 `centre`）；`minimap_scale 0.368` 是「小地图像素 / 底图像素」的固定比例（固定尺度匹配的根据）。
- `area.png`/`feat.png` 是区域/特征掩码（用于过滤迷雾与匹配）。

### 2.6 AzurAssistant：地图目录 + 小地图框 + 道路

`assets/navigation/maps.json`（节选）：

```json
{
  "SchemaVersion": 2, "Version": "3.3.0",
  "Maps": [
    {
      "Id": "701001", "Name": "家园", "Floor": 0,
      "CoordinateVersion": "home-pixel-v1",
      "Width": 8192, "Height": 8192,
      "FeatureFile": "home-features.bin",
      "FeatureSha256": "3ae4299d…",
      "LocalMapScale": 2.13335,
      "MinimumLocalMapScale": 0.9, "MaximumLocalMapScale": 4.5,
      "MovementScale": 1.0,
      "Source": "蓝色星原：旅谣 · 家园地图 701001",
      "Teleports": [
        {"Id": "home-portal", "Name": "家园", "X": 4096, "Y": 3314,
         "ArrivalMapId": "701001", "ArrivalRadius": 45, "UsesHomePortal": true}
      ],
      "TerrainDetailFile": "home-terrain-detail.bin"
    }
  ]
}
```

`assets/navigation/layout.json`（夏露露村 200000；小地图框是定位时最关键的标定）：

```json
{
  "SchemaVersion": 3, "Version": "1.2.0", "MapId": "200000", "Floor": 0,
  "CoordinateVersion": "village-pixel-v1", "Width": 2048, "Height": 2048,
  "Minimap": {"X": 64, "Y": 45, "Width": 160, "Height": 160},
  "MinimapCenter": {"X": 144, "Y": 124}, "MinimapRadius": 67,
  "Teleport": {"Id": "village-star-node", "Name": "夏露露村·星脉节点",
               "X": 1314, "Y": 682, "LandingX": 1255.6, "LandingY": 709.2},
  "Notes": "坐标以参考图左上角为原点，向右为 X 正方向，向下为 Y 正方向。节点中心与传送落点分别记录。"
}
```

`assets/navigation/home-roads.json`（家园固定路网）：

```json
{
  "SchemaVersion": 1, "CoordinateVersion": "home-pixel-v1",
  "WalkabilitySha256": "87642565…",
  "Shop": 1,
  "Points": [{"X": 3536, "Y": 3315}, {"X": 4096, "Y": 3314}, "…"],
  "Paths": [[0,1,2], [0,16,3,17,5], [2,18,4,19,7], [5,6,7],
            [1,25,8], [3,14], [4,10], [4,26], [6,12],
            [8,9,10,11,12,13,14,15,8], [20,1], [6,21,22,23,24]]
}
```

- `Points` 是 8192 底图像素；`Paths` 是点的下标序列；`Shop: 1` 是小铺所在的点。配合 `home-walkability.bin`（排除水面/迷雾）与 `HomeRoadNetwork.Plan()`，就能在**完全不处理高度**的情况下，从家园出生点沿道路走到栗栗花小铺（`HomeShopTravel.MoveAsync`，到达半径 10px，4 分钟超时）。
- 定位识别资源是 `assets/navigation/recognition.json`（每个模板带 `Search` 区、`Threshold`、`Crop`、`Sha256`、`Source`）——例如 `adventure-title` 搜索区 (72,16,151,62)、`teleport-icon` 全屏搜索 (30,100,1760,875)。这说明他们的大地图定位是「模板找图标/标题 + 特征文件找地形」。

---

## 3. 各家「定位」具体怎么做

### 3.1 ok-ap（地形配准 + 箭头）

- **大地图定位**（`src/image/map_location.py`）：
  1. 对当前帧做 SIFT（`nfeatures=8000`，mask 掉 HUD 边缘），对 `reference.jpg` 预建 SIFT + FLANN；
  2. 比值测试 0.74 + 每个地标只投一票 → `estimateAffinePartial2D`（RANSAC 1.8px）→ 再按 UI 实际的 3 自由度（scale + 平移，不旋转）重拟合；
  3. 约束：内点 ≥ 12、凸包面积 ≥ 1.5%、中位误差 ≤ 0.85px、不能有明显旋转 → 输出 `MapView(scale,left,top)`，`screen_to_map()` 把屏幕点换到底图像素（再经 `MapProjection.pixel_to_world()` 换成米）；
  4. **玩家箭头**：金色 HSV 阈值 + 连通域 + 「带尾翼缺口 + 小圆点」形状模板，输出箭头位置与角度（`PlayerPosition.heading_deg`，+Z=0、+X=90）；屏幕外时有「回中按钮」判定。
- **小地图定位**（`src/image/route_navigation.py`）：
  - 固定区域 `x∈[77,214]/1920, y∈[55,192]/1080`（≈137×137）是 1080p 下的小地图；对区域内地形做高通「地形纹理」归一化，环带 mask（t²∈(21²,67²)）去掉中心玩家与最外圈；
  - `MinimapLocator` 先局部配准，再做绝对校正（自相似度阈值 0.10 过滤平坦区域）；小地图视野半径约 60m（196.6 底图像素）。
  - **朝向**：`minimap_heading(frame)` 在 (127..164, 105..142) 找金色小箭头，7 组候选中用 IoU + 小白点判方向；`minimap_heading(frame, camera=True)` 在 (77..214, 55..192) 用**半透明 98° 视野锥的两条边**亮度差判**镜头朝向**（角色未动时镜头也可能转）。
- **路线执行**：`RouteNavigation` 用 pose 序列（`x,z,flying,jump,lift`）驱动 W/A/S/D；每帧从定位器得 (x,z) 与 heading，换算「下一段方向 − 当前朝向」成 8 方向键；跳跃/下马/飞行在 pose 上打标，录像时由按键状态自动写 `jump` / `lift`，复现时按标记按下/松开，落地由高度提示（OCR「高度」）确认。

### 3.2 Copilot（固定尺度小地图匹配 + 三角网格 + 道路）

- **小地图定位**（`tasks/map/minimap/minimap.py`）：
  - 前提：游戏设置「小地图锁定模式=锁定方向」；小地图是固定尺度的正北图。
  - Tier 1（每帧）：在**预测位置附近的小窗**里做 masked 颜色匹配；先用残差把地图图标/视野锥/半透明场景遮掉，再在剩余像素上计分；输出世界米 `(x,z)`。
  - Tier 2（按需）：全图半尺度边缘匹配得到候选，再用 Tier 1 验证；全局定位必须下一帧再次确认「仍在附近」才上报。
  - 箭头/视野锥用于朝向。
- **大地图/传送**：`bigmap` 识别传送图标与标题，`markers.json` 记录解锁状态；规划器把目标点按最近**已解锁传送落点**分组。
- **寻路**：
  - 三角 navmesh A*（`navmesh.py`）+ funnel 拉直；三角网格不可达时退回 `WalkGrid` A*（8 邻域；代价见 §2.5；`objects.json` 的灌木/石/矿/树/纤维植物设为不可走；`STRAIGHT_SLACK=1.15` 控制直线 vs 绕路）；
  - 道路图（`roads.py`）：`OFFROAD=2.5`，道路/小径/桥链接；长距离默认优先走道路；
  - 规划器（`planner.py`）：传送落点分组 → 最近邻 + 2-opt → 每段 ≤ 1000m、≤ 30 个目标；不可达对代价 ×20（单向：下落可去不可回）；
  - 3D 飞行：README 描述大量实机规则（地形高度预测、多层崖檐、射线隧道、跨谷桥面层高、螺旋下降等）——属于 P3。

### 3.3 APAP（高程场 + A*）

- `nav_astar.py`：
  - 读 `nav_mesh_<sid>.npz`（自建 `navmesh`：顶点/三角/标签）；栅格化成 `tag_grid`（255 不可走 / 1 水 / 0 地面 / 4 道路）与 2m 精度网格；同时有全量碰撞体顶高图 `obs_h`；
  - 过 `load_apnav_pack` 时直接用 `.apnav` 的 `ground_h`（地面高度）与 `obs_h`（障碍顶高），从而能判断「悬崖上方 vs 下方」「可跳/可落」；
  - 代价含墙距惩罚、基础连续路网、历史卡点记忆；`vertical_seconds_smooth(delta_m)` 用升降速度把垂直差折成时间；
  - 另有低空避障航线规划（飞行）。
- `terrain.py`：`load_terrain_heightmap` / `sample_terrain_map`（4m 精细网格 + 全量碰撞体网格；用 8192 底图像素，`scale 3.2768`（弗利斯）/`3.900952`（新芽））；`resolve_map_minimap_radius_m` 处理小地图 60m 半径。
- `elevation.py`：`sample_elevation` 对 `elevation/<id>.json` 做双线性采样（优先 256×256 网格，不足时退回 terrain），`enrich_points_with_z` 给路线点补 z。
- `src/image/minimap_locator.py` / `src/map/planner.py` 等：小地图定位与路线规划（本次未逐行读，结构同 Copilot）。

### 3.4 AzurAssistant（地图目录 + 小地图模板）

- `NavigationRecognizer`（约 56KB 的 C#）管页面/位置观测；`MapPosition` 存坐标（px）；`CoordinateMover` 把目标点转成移动键（含转身、到点、卡住处理）；`NavigationMapCatalog` 读 `maps.json`；`NavigationSession.LocalMap.cs` 处理大地图。
- 它把定位拆成「世界页/小地图/大地图/家园」几种 observation，**每种页面有自己的识别模板和位置来源**，页面不稳定时不接受坐标——这个「页面门控」值得抄：不要在地图还没打开或还在过场时读坐标。

---

## 4. 各家的「高低差」处理清单

| 问题 | ok-ap | AzurAssistant | APAP | Copilot |
|---|---|---|---|---|
| 上下坡 | 教学路线里录「俯仰镜头 + 前进」；路线 pose 带 flying/lift | 家园基本平面（固定道路）；世界地图定位不涉高度 | elevation 高度场（256×256，双线性）+ `climb_speed`/`descent_speed` 折时间；nav2d 有 `climb_ledge` | walk 网格有 `steep`（代价 2）与 `cliff`（由 cliff_m 生成）；navmesh 的 `climb 0.45`、`max_slope 50°` |
| 跳跃/下落 | pose 上的 `jump` 标记（按下空格）+ 落地复检 | 未做 | 跳跃/下落/升降链接（`nav_graph`/player links 类似物；A* 代价） | `player_links`: step/jump(310)/drop(3328)/gap(518)/pad(39)；A* 按类型加代价；规划器对不可达对 ×20（下落单向） |
| 断崖/崖沿 | 一般绕行/录路线；飞行越过 | 无 | nav2d `unwalkable` vs `climb_ledge`；`cliff_refined` 说明（cliff_m 3.2、ledge_m 2.0） | walk `cliff` band + `blocked_share`；`cliff_side=high`；objects 里的石块/灌木阻挡 |
| 飞行 | **完整**：镜头俯仰、起飞/降落、下马（`RoutePose.flying/lift`，`untimed` 观测） | 无 | 低空避障航线（3D 碰撞顶高 + 射线） | **完整**：3D 地形高度预测、浮空岛、隧道走廊、跨谷桥面、螺旋下降、等（README） |
| 多层/洞窟 | 路线教学天然支持（录进去） | 无 | `obs_h` 顶高图 + `.apnav` 2m 层 | navmesh 3D 三角 + 层高、portal links |
| 转向 | 8 方向键 + 每帧 heading 反馈；`_turn` 与 `DIRECTIONS` | `CoordinateMover` 相对方向 | 同路线 | 输入控制（world/walk）按「朝向误差」转镜头 |

---

## 5. 我们这边可执行的落地方案

### 5.1 短期（配合 task-2 的 `bso_gi/navigation`）

1. **数据模型**（纯 JSON，参考 APAP 的最小组）：
   ```json
   {
     "schema": 1,
     "map_id": "701001",
     "cell_m": 2.0,
     "bounds": [xmin, zmin, xmax, zmax],
     "cols": 350, "rows": 350,
     "grid_h": [/* 每个格子的高度（米），或 null=未知 */],
     "walk": [/* 0=不可走 1=可走 2=水 3=道路 4=崖沿/可跳 5=陡坡（可用 run-length / base64） */],
     "jump_links": [{"from": [x, z], "to": [x, z], "kind": "jump|drop|step|pad", "cost_s": 0.6}],
     "points": [{"id": 1, "x": 0.0, "z": 0.0, "h": 100.2, "name": "…"}],
     "meta": {"units_per_meter": 3.900952, "source": "…", "created": "2026-12-15"}
   }
   ```
   - 高差代价：`cost = dist * (1 + max(0, |Δh|/cell - slope_free) * slope_factor)`；相邻格高差超过 `climb_max` 则禁止（除非显式 jump_link）。task-2 已实现 8 邻域 + 坡度/高差代价 + 跳跃点；**这里只需补「数据从哪来」**。
   - 高度来源优先级：官方 `elevation`/terrain（有就用）→ 大地图/截图估读（P3，别硬做）→ 无高度（高程=0，退化为 2D）。**第一版不要为了高程卡住**。
2. **定位**：
   - 第一版：只做**小地图定位**（固定 1920×1080 裁切，区域与 ok-ap 相同：x 77..214、y 55..192）：
     - 先用「地形归一化 + 局部配准」或「固定尺度颜色/边缘模板匹配」求位置；用 gold arrow 模板求朝向（ok-ap 的 `minimap_heading` 形状可以直接复刻：8 方向/2° 步长的箭形模板 + 尾部小白点）。
     - 朝向 → 网格方向的转换接口（task-2 预留）：`screen_heading_deg`（地图正北为 0，顺时针）→ 世界方向 `(dx, dz) = (sin θ, cos θ)`（ok-ap 约定：+Z 为 0°、+X 为 90°；注意底图 Y 轴向下，世界 Z 与像素 Y 方向相反）。
   - 第二版：大地图 SIFT/特征配准（ok-ap 的 `map_location.py` 流程可照抄；先把 reference 缩到 1536×1536 或 8192 优化预建 SIFT）。
   - 前提检查：游戏「小地图锁定方向」要开；只接受 1920×1080；页面门控（不在世界/地图页面就不读定位）。
3. **家园导航（P1）**：直接抄 AzurAssistant 的 `home-roads.json`（27 点 + 11 路径 + 可走性）和 ok-ap 的 `map.json` 的 home 传送点（像素↔世界），走固定路网到栗栗花小铺。**不需要高度**。可先用 ok-ap 的 `MapProjection` 把 8192 像素与米互换。
4. **路线 JSON**（读/写）：
   ```json
   {"schema": 1, "map_id": "100000", "start": [x, z], "end": [x, z],
    "waypoints": [{"x": 0.0, "z": 0.0, "h": 0.0, "kind": "walk|jump|drop|climb|teleport|fly", "hold_s": 0.0}],
    "meta": {"cell_m": 2.0, "source": "manual|recorded|planned"}}
   ```
   - 与 ok-ap 的 `RoutePose` 兼容：`kind=jump/fly` 对应 `jump/flying`；`hold_s` 对应按键保持时间。
5. **执行层**：W/A/S/D + 镜头（滚轮/鼠标）——本项目已有输入后端；`bso_gi/navigation` 只负责「朝哪走/走多久/何时跳」，视觉模块负责「朝向」和「到没到」。移动闭环建议**每 0.2–0.4s 取一次定位**（ok-ap 的最短按键 0.65s 上限、Copilot 的 `LINK_M=120` 聚簇等都是工程细节，可后调）。

### 5.2 中期（P2）

- **路线教学（teach & repeat）**：ok-ap 的路线录像最省心——录一遍手动走的路线（起点、中途坐标、俯仰/跳跃/飞行标记），复现时用定位器贴线。若我们的小地图定位能稳定在 ±0.5m，这是性价比最高的「上下坡/跳跃」方案（**不必自己解决全部 3D**）。
- **接入数据**：按需导入 APAP/Copilot 的地图数据做**对照验证**（坐标系统不同，不能直接用）；优先用我们的截图/官方数据重新烘焙。
- **家园以外的 2D 网格**：可先按 Copilot `walk.json` 的图例（blocked/land/water/steep/obstacle/road/near）设计；我们的版本号/资源号不同，需要自己烘焙（`dev_tools/map_extract.py` 的思路是读取游戏资源纹理 + 导航网格；本项目不读游戏内存，只能从纹理/截图来，**这一步要单独立项评估**）。

### 5.3 长期（P3）

- navmesh 三角网格 A* + funnel、3D 飞行；多图层/洞窟；跨谷/悬崖保护。参考 Copilot 的 `navmesh.py`（结构清晰，MIT 可借鉴思路，代码不直接拷）。

### 5.4 风险与限制

- 纯视觉的定位精度取决于底图质量与游戏设置（小地图锁定方向、缩放）；180° 旋转/地图切换要重新定位。
- 游戏更新（版本 1.0.1 → 1.0.2 等）会改地图资源号与坐标尺度；所有地图/投影数据必须带 `source package/version`，并在使用时校验（AzurAssistant 的 `maps.json` 就带 `SourcePackage`）。
- 数据来源合规：**不从内存读**；只使用截图/公开纹理/开源项目里的公开数据；不修改游戏文件。
- 当前不连游戏、不实机测试；以上方案先用单元测试/离线截图验证。

---

## 6. 结论（给 lead 的几句话）

- 想做「开放世界的高差寻路」，数据上就三件事：**世界坐标（小地图/大地图定位）→ 可走网格/网格图（含高度或陡坡/崖沿/跳跃链接）→ 带高差代价的 A***。四个项目都不例外；差别只在数据来源（游戏 navmesh vs 自建高程）和是否支持飞行。
- **不用现在就追求完整 3D**：ok-ap 的「教学-复现 + jump/flying 标记」与 AzurAssistant 的「固定路网」都能在纯视觉下把事做成，先落地一个 2D 路网（尤其家园）更稳。
- 四个项目里，**APAP 的 elevation/nav_2d/road_lines JSON 是数据格式的最佳范本**（字段少、语义清楚、含升降速度与崖沿）；**Copilot 的 walk/navmesh/player_links 是「高差边」的最佳范本**；**ok-ap 的 `MapProjection` + 小地图 heading 是最能直接抄的定位层**。
- 需要重新采集的东西：我们自己的地图参考图、投影（units_per_meter / offset / rotation）、小地图裁切区与箭头模板、以及（若要做高差）高程场/可走网格。**不要照抄 APAP/Copilot 的坐标（日服/三测/1280×720）**。

---

## 7. 参考链接（源码 / 数据）

- ok-ap：<https://github.com/longer-sausage/ok-ap>
  - 地图/投影：`src/data/game_map.py`、`assets/map/*/map.json`
  - 定位：`src/image/map_location.py`（SIFT + 箭头）、`src/image/route_navigation.py`（小地图配准 + `minimap_heading`）
  - 路线/执行：`src/route/navigation.py`（`RoutePose`、`RouteKeys`、飞行/下马）、`src/route/store.py`
  - 模板/路线数据：`assets/map/701001/map.json`（家园）
- AzurAssistant：<https://github.com/1848639272/AzurAssistant>
  - `assets/navigation/maps.json`、`layout.json`、`recognition.json`、`home-roads.json`
  - `AzurAssistant/Game/Navigation/`（`NavigationRecognizer.cs`、`MapPosition.cs`、`CoordinateMover.cs`、`NavigationSession*.cs`、`HomeRoadNetwork.cs`、`MapAssistedTravel.cs`、`MapTeleporter.cs`）
  - `AzurAssistant/Features/HomeCenter/HomeShopTravel.cs`（家园道路导航）
- AzurPromilia-AutoPilot：<https://github.com/xeKapw/AzurPromilia-AutoPilot>
  - `assets/map/elevation/felis.json`、`assets/map/nav_2d/nav2d_felis.json`、`assets/map/nav_exp/road_2d_lines_100.json`、`assets/map/z_cal_pins_felis.json`、`assets/map/official_tables/map_scale_and_tp.json`
  - `src/map/elevation.py`、`src/map/terrain.py`、`src/map/nav_astar.py`、`src/image/minimap_locator.py`
- AzurPromiliaCopilot：<https://github.com/X-Zero-L/AzurPromiliaCopilot>
  - `assets/map/100000/100000.json`、`walk.json`、`roads.json`、`objects.json`、`navmesh.npz`（未下载，仅看文件树/README）
  - `tasks/map/minimap/minimap.py`、`tasks/map/route/navmesh.py`、`walk.py`、`roads.py`、`planner.py`、`dev_tools/map_extract.py`、`dev_tools/nav_bench.py`
- 抓取时用到的 API：GitHub Contents API（`/repos/<owner>/<repo>/contents/<path>?ref=<branch>`，`Accept: application/vnd.github.raw`）+ jsDelivr 镜像；B 站 `x/web-interface/view`（视频元数据）。（`search/type` 接口对本次请求返回 412。）
