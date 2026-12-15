# 导航模块（bso_gi/navigation）

《蓝色星原：旅谣》纯视觉自动化助手的高程感知寻路。**纯 Python + numpy**：
不读游戏内存、不改游戏文件、不碰窗口。输入只有导航网格 JSON 和视觉模块
给的朝向角。

| 文件 | 内容 |
|---|---|
| `grid.py` | 数据模型：`NavGrid`（高程 / 障碍 / 地形代价）、`Waypoint`、`SpecialPoint`、网格 JSON 读写 |
| `astar.py` | A* 寻路：8 邻域、坡度 / 高差代价、跳跃 / 滑索特殊边；`SearchOptions`、`find_route`、`find_path` |
| `route.py` | 路线数据结构 `Route` / `RouteStep` 与路线 JSON 读写 |
| `heading.py` | 屏幕朝向与网格方向换算：`HeadingConverter`、`heading_from_pose` 等 |

## 坐标系

- **网格坐标** `(x, y)`：x 向右（东）增大，y 向下（南）增大，和屏幕 / 图像一致。
- **世界坐标** `(wx, wy)`：`wx = origin[0] + x * cell_size`，`wy = origin[1] + y * cell_size`。
  `origin` 是格子 `(0, 0)` **中心**的世界坐标，`cell_size` 是格子边长（米）。
  世界坐标只用于和定位结果对接，寻路全在网格坐标里做。
- **高程** `elevation[y][x]`：米。JSON 里的二维数组同样是**行 = y、列 = x**。
- **朝向**：0° = 屏幕正上方（网格北 = `(0, -1)`），顺时针为正。

## 导航网格 JSON（`format: "bso-nav-grid"`）

```json
{
  "format": "bso-nav-grid",
  "version": 1,
  "name": "main_area",
  "cell_size": 2.0,
  "origin": [100.0, 200.0],
  "width": 5,
  "height": 4,
  "elevation": [
    [0.0, 0.0, 0.5, 1.0, 1.0],
    [0.0, 0.0, 0.5, 1.0, 1.0],
    [0.0, 0.0, 0.5, 1.0, 1.0],
    [0.0, 0.0, 0.5, 1.0, 1.0]
  ],
  "blocked": [
    [false, false, false, false, false],
    [false, true,  false, false, false],
    [false, true,  false, false, false],
    [false, false, false, false, false]
  ],
  "terrain_cost": [
    [1.0, 1.0, 1.0, 1.0, 1.0],
    [1.0, 1.0, 1.0, 2.5, 1.0],
    [1.0, 1.0, 1.0, 2.5, 1.0],
    [1.0, 1.0, 1.0, 1.0, 1.0]
  ],
  "waypoints": [
    {"id": "home", "x": 0, "y": 0, "name": "家园", "tags": ["据点"]},
    {"id": "camp", "x": 4, "y": 3, "name": "营地"}
  ],
  "specials": [
    {"kind": "zipline", "x": 1, "y": 3, "to": [4, 0],
     "bidirectional": true, "cost": 3.0, "label": "山脚滑索"},
    {"kind": "jump", "x": 2, "y": 0, "to": [2, 2]}
  ]
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `format` / `version` | 建议 | `"bso-nav-grid"` / `1`；有 `format` 但不是这个值会拒绝加载 |
| `name` | 否 | 地图名，会写进路线 JSON 的 `grid` |
| `cell_size` | 否 | 格子边长（米），默认 `1.0` |
| `origin` | 否 | 格子 `(0, 0)` 中心的世界坐标，默认 `[0, 0]` |
| `width` / `height` | 是 | 宽高（格数）。`elevation` 形状必须为 `(height, width)` |
| `elevation` | 是 | 高程（米），`height` 行 × `width` 列，不能有 NaN / inf |
| `blocked` | 否 | 障碍掩码，`true` = 不可走，默认全 `false`。也兼容 `"walkable"`（`true` = 可走） |
| `terrain_cost` | 否 | 地形代价倍率（> 0），默认全 `1.0`（全 1 时保存不写这行）。越大越不想走：沼泽 2.5、草丛 1.2 |
| `waypoints` | 否 | 路点列表：`id`（必填）、`x`/`y`（必填）、`name`、`tags`。寻路时可以直接用 `id` 当起点/终点 |
| `specials` | 否 | 特殊点列表，见下 |

### 特殊点 `specials`

- 只写 `x`/`y`/`kind`（不写 `to`）：**标记点**，A* 把它当普通格子走，不产生额外边。
- 写了 `to: [x2, y2]`：产生一条**跨越边**，可以从本格直接到目标格。跨过去
  **不检查中间格子和高差**（跳崖 / 滑索就是干这个的），但两端格子必须可走且不能越界，
  否则这条边被忽略（`NavGrid.validate()` 会列出来）。
  - `kind`：动作名，写进路线的 `action`。常用 `"jump"`（跳）、`"zipline"`（滑索）、`"climb"`（攀爬），也可以是自定义字符串。默认 `"jump"`。
  - `bidirectional`：默认 `true`（目标格也能跨回来）；`false` 表示只能单向往。
  - `cost`：跨过去的代价（米当量）。不写则 = 两格直线水平距离 × `SearchOptions.special_factor`（默认 0.25，即滑索/跳跃比走路便宜很多）。
  - `label`：备注名，会带进路线步骤的 `label`。

## A* 寻路

```python
from bso_gi.navigation import NavGrid, SearchOptions, find_route, find_path

grid = NavGrid.load("maps/main_area.json")
route = find_route(grid, (0, 0), "camp")            # 格子 / 路点 id / Waypoint
if route is not None:
    for step in route.steps:
        print(step.x, step.y, step.action, step.cumulative)
    route.save("logs/route.json")

path = find_path(grid, "home", "camp")              # 只要格子坐标列表
```

走不到返回 `None`；起点/终点越界或踩在障碍上抛 `ValueError`；路点 id 不存在抛 `KeyError`。

### 一步的代价

从格子 A 走到格子 B：

- 水平距离 `h`：正交一步 = `cell_size`，对角一步 = `cell_size × √2`。
- 高差 `dh = elev[B] - elev[A]`，坡度 `grade = |dh| / h`。
- `grade > tan(max_slope_deg)` 的边**不可走**（陡坡、悬崖靠特殊点跨越）。
- 代价 = `h × (1 + factor × grade) × 两端 terrain_cost 的平均值`；
  上坡用 `uphill_factor`，下坡用 `downhill_factor`，平地 factor = 0。
- 对角一步默认**不许切角**：两个正交邻格有一个不可走就不能斜穿。

### `SearchOptions`

| 参数 | 默认 | 说明 |
|---|---|---|
| `allow_diagonal` | `True` | 8 邻域；`False` = 只走 4 邻域 |
| `corner_cutting` | `False` | 对角走时是否允许贴着障碍角切过去 |
| `max_slope_deg` | `35.0` | 可走的最大坡度（度）；`>= 90` 不限制。`abs(dh) / h > tan(该角度)` 不可走 |
| `uphill_factor` | `1.0` | 上坡额外代价系数：每 1 单位坡度，代价 ×(1 + 系数×坡度) |
| `downhill_factor` | `0.25` | 下坡额外代价系数（默认下坡比上坡便宜） |
| `special_factor` | `0.25` | 特殊点没写 `cost` 时的代价系数（乘直线水平距离） |
| `heuristic_weight` | `1.0` | 启发式权重。1.0 = 最优代价路线；调大更快但不保证最优 |

启发式用「直线水平距离 × 每米最低代价」，默认 `heuristic_weight=1` 时是可采纳的，
所以默认给的是最优代价路线。

## 路线 JSON（`format: "bso-nav-route"`）

下面是 `find_route(grid, "home", "camp")` 在上面的示例网格上的真实结果
（数值取整到 4 位纯为排版好看）：先沿 (0,0)→(1,0)→(2,0) 走到跳点，
用 `jump` 一步落到 (2,2)（跳点代价 = 4 米 × 0.25 = 1.0，比绕两步便宜），
再斜走到 (3,3)、绕开右侧的沼泽走到营地。

```json
{
  "format": "bso-nav-route",
  "version": 1,
  "grid": "main_area",
  "cell_size": 2.0,
  "start": [0, 0],
  "goal": [4, 3],
  "total_cost": 10.8284,
  "length": 12.8284,
  "steps": [
    {"x": 0, "y": 0, "world": [100.0, 200.0], "elevation": 0.0,
     "action": "start", "cost": 0.0, "cumulative": 0.0},
    {"x": 1, "y": 0, "world": [102.0, 200.0], "elevation": 0.0,
     "action": "walk", "cost": 2.0, "cumulative": 2.0},
    {"x": 2, "y": 0, "world": [104.0, 200.0], "elevation": 0.5,
     "action": "walk", "cost": 2.5, "cumulative": 4.5},
    {"x": 2, "y": 2, "world": [104.0, 204.0], "elevation": 0.5,
     "action": "jump", "cost": 1.0, "cumulative": 5.5},
    {"x": 3, "y": 3, "world": [106.0, 206.0], "elevation": 1.0,
     "action": "walk", "cost": 3.3284, "cumulative": 8.8284},
    {"x": 4, "y": 3, "world": [108.0, 206.0], "elevation": 1.0,
     "action": "walk", "cost": 2.0, "cumulative": 10.8284}
  ]
}
```

| 字段 | 说明 |
|---|---|
| `grid` | 地图名（`NavGrid.name`） |
| `cell_size` | 格子边长（米） |
| `start` / `goal` | 起终点格子 |
| `total_cost` | 总代价（寻路代价，不等同于距离） |
| `length` | 水平距离总和（米） |
| `steps[]` | 依次经过的格子（含起点）。`action`：起点 `start`、普通移动 `walk`、特殊边用特殊点的 `kind`（如 `jump` / `zipline`）。`cost` 是进入这一步的代价，`cumulative` 是累计代价。`label` 仅在特殊点有名字时出现 |

读写：`route.save(path)` / `Route.load(path)` / `route.to_dict()` / `Route.from_dict(d)`。
`route.cells` 是格子坐标列表，`route.special_steps` 是特殊动作步骤，`route.describe()` 是一行中文摘要。

## 朝向换算（对接视觉模块）

视觉模块 `bso_gi.vision.minimap.MinimapPose.heading_deg` 的角度是
**0° = 屏幕正上方，顺时针**。小地图可能被旋转（游戏「锁定方向」模式时地图会跟着角色转），
`map_rotation_deg` 表示**小地图图像上方对应的网格朝向**：

```
网格朝向 = 屏幕朝向 + map_rotation_deg        (mod 360)
按 W/A/S/D：网格朝向 = 屏幕朝向 + input_deg + map_rotation_deg
```

```python
from bso_gi.navigation import HeadingConverter, heading_from_pose

conv = HeadingConverter(map_rotation_deg=0.0)   # 小地图北朝上
h = heading_from_pose(pose)                     # MinimapPose.heading_deg；取不到返回 None
if h is not None:
    dx, dy = conv.face_vector(h)                # 角色面朝的网格方向（单位向量）
    step = conv.face_step(h)                    # 最接近的 8 邻域格子方向
    h_move = conv.move_heading(90, h)           # 面朝 h 时按 D，会往哪个网格朝向走
    turn = conv.turn_to_step(h, 1, 0)           # 当前朝 h，要往网格东走，需转多少度（顺时针为正）
```

底层函数：`heading_to_vector`、`vector_to_heading`、`step_to_heading`、`heading_to_step`、
`shortest_turn`、`screen_heading_to_grid_heading`、`grid_heading_to_screen_heading`、
`input_to_grid_heading`。`heading_from_pose` 只做 duck-typing（读 `.heading_deg` 属性或
dict 的 `"heading_deg"` 键），导航模块不 import 视觉模块、不依赖 cv2。

## 测试

```bat
E:\sd-stack\venv310\Scripts\python.exe tests\test_navigation.py
```

覆盖：平地最短路径、绕障（含禁止切角）、坡道 / 高差、陡坡不可走、跳跃 / 滑索特殊点、
不可达、路点寻路、网格与路线 JSON 往返、朝向换算。输出 `ok` / `FAIL`，退出码 0 / 1。
