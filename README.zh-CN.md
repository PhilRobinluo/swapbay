# SwapBay · 本地模型热切舱

> **一个本地端口，统管全部推理引擎，告别统一内存 OOM。**

一台 64 GB 或 128 GB 的 Apple Silicon Mac 上，你同时装了 **oMLX**（日常主力）、**Rapid-MLX**（零缓存稳态回退）、**Strata**（重型 256K 推理）、**LM Studio**（常驻语音嘴替）和 **Ollama**（向量检索）。

真正跑起来的时候最容易翻车：两个编程 Agent 同时开工，一个打 `:8000`，一个拉 `:8089`，两份重型权重抢同一池 Metal 统一内存，机器直接卡死，连常驻语音输入都被一起拖垮。

**SwapBay** 是一个零第三方依赖的本地模型交换台，在所有引擎前面只暴露一个 OpenAI 兼容端口（`127.0.0.1:4375/v1`）。重型互斥舱同一时刻最多运行 **1 个**；语音与向量等保护舱硬锁常驻，永不被误停或卸载。

## 为什么单引擎总打架

```text
  外壳层      [ Orca ]          [ T3 Code / IDE ]
                   \                    /
  插座层      [ Pi ]   [ OpenCode ]   [ Magpie ]       [ 语音 / 实时流 ]
                  \         |            /                      |
  总台层      [         SwapBay 核心 :4375         ]            | P0 旁路
                P0-P3 队列 · 等完再切 · 60s 冷却锁              | (永不阻断)
                   /      |       \              \              v
  引擎层      [oMLX] [Rapid-MLX] [Strata]  [Ollama :11434] [LM Studio :1234]
              (互斥重型舱：同时仅开 1 个)       (独立保护舱：常驻硬锁)
```

- **Wait-to-Drain（等完再切）**：切换前先等当前回复输出完毕，绝不半路斩断流式对话。
- **60 秒防乒乓冷却锁**：两个 Agent 交替请求不同重型模型时不会来回颠簸拉起（手动点击或传 `force=true` 可立即强切）。
- **温和 `SIGTERM` 清理孤儿进程**：自带 `/usr/sbin/lsof` 兜底与 oMLX 默认 25 秒优雅退出窗口，让 Metal 锁定内存和 SSD KV 缓存安全释放后再视情况升级 `SIGKILL`。
- **保护端口硬锁**：语音实时通道（`:1234`）与向量服务（`:11434`）写死在 `forbidden_stop_ports` 中，拒绝停止，也禁止把保护权重挂载进重型互斥舱。
- **采样参数 100% 透传**：SwapBay 只管硬件与显存安全，绝不篡改客户端传来的 `temperature`、`top_p`、`top_k`、`presence_penalty`、`reasoning_effort`、`tools` 与 `tool_choice`。
- **零运行时依赖**：后端纯 Python 3.10+ 标准库，前端零构建纯 HTML/CSS/SVG/JS。

## 30 秒体验 Demo（无需本地模型）

不用安装任何模型，也不会改动你机器上的任何服务或配置文件：

```bash
git clone https://github.com/PhilRobinluo/swapbay.git
cd swapbay
SWAPBAY_DEMO=1 python3 -m swapbay up
```

![SwapBay 交互演示动图](docs/screenshots/swapbay-demo.gif)

## 安装方式

**方式 A — 软链启动器（无需任何构建工具）：**

```bash
git clone https://github.com/PhilRobinluo/swapbay.git
cd swapbay
./install.sh
swapbay demo
```

**方式 B — 标准 Python 安装（`uv tool` / `pipx` / editable）：**

```bash
uv tool install git+https://github.com/PhilRobinluo/swapbay.git
# 或本地安装：
pipx install .
# 或开发模式：
python3 -m pip install -e .
```

两种方式均为零第三方运行时依赖（后端纯 Python 3.10+ 标准库，前端零构建）。

打开 `http://127.0.0.1:4375`，可以直接体验四层交换台、1.5 秒平滑热切、琥珀色 P0 语音旁路、按格式过滤的本地权重挂载器，以及纯内存模拟的客户端一键接入/回滚。

![SwapBay 四层钛金交换台（Demo 演示模式）](docs/screenshots/switchboard-overview.png)

### 安全换挂本地权重

只列出与目标引擎格式（MLX / GGUF）匹配的本地权重；格式不匹配返回 `400`，受保护的实时/向量权重硬拦截返回 `403`。

![SwapBay 本地权重挂载器（Demo 演示模式）](docs/screenshots/switchboard-weight-picker.png)

## 一键扫描你的 Mac

仓库里不写死任何个人路径或私有模型名。运行只读扫描即可识别芯片、统一内存、已装引擎、本地权重与客户端：

```bash
swapbay scan            # 只读汇总
swapbay scan --json     # JSON 输出
swapbay scan --write    # 生成专属 ~/.config/swapbay/config.json
```

所有个人启动命令与模型路径只保存在 `~/.config/swapbay/config.json`，不会进入 git 仓库。

### 引擎边界与单独使用 Ollama / LM Studio

- **互斥重型引擎（检测到自动生成配置）：** `oMLX`（`:8000`，`--model-dir` 自动指向父目录）、`Rapid-MLX`（`:8080`，模型路径紧跟 `serve` 作为位置参数）、`Strata`（`:8089`，默认带 `--vision off --tune skip --access local` 并从文件名推断 `--model` / `--family`）以及 `llama-server`（`:8081`，自动解析分片目录的首个 `.gguf` 文件）。
- **默认常驻保护引擎：** `LM Studio`（`:1234`）与 `Ollama`（`:11434`）默认放入 `protected_lanes`，确保 SwapBay 绝不误停或卸载它们。
- **只装了 Ollama 或 LM Studio 怎么办？** SwapBay 会自动工作在**保护舱直通模式**——请求仍可经 `127.0.0.1:4375/v1` 获得 P0–P3 排队、`/v1/models` 聚合和客户端一键接入；等你再装 `oMLX`、`Rapid-MLX`、`Strata` 或 `llama-server` 时自动激活重型互斥热切。
- **自定义虚拟环境路径（如不在 `PATH` 中的 `omlx`）：** 把可执行文件加入 `PATH`，或直接在 `~/.config/swapbay/config.json` 的 `mutex_lanes[].start_cmd` 里填写真实路径。

可选 `llama-server` 互斥舱配置片段（加到 `mutex_lanes`）：

```json
{
  "id": "llama-gguf",
  "label": "Llama.cpp GGUF",
  "engine": "llama-server",
  "model_id": "llama-gguf",
  "port": 8081,
  "start_cmd": ["llama-server", "-m", "~/Models/gguf/model.gguf", "--host", "127.0.0.1", "--port", "8081", "-c", "32768"],
  "format": "gguf"
}
```

## 接入常用 Agent 客户端

```bash
swapbay connect pi --dry-run
swapbay connect opencode --dry-run
swapbay connect magpie --dry-run
```

- **Pi**：增量合并 `~/.pi/agent/models.json` 下的 `providers.swapbay`，写入前自动备份并支持原子回滚。
- **OpenCode**：写入 `opencode.json` 的 `provider.swapbay`，同时自动检测 `opencode.jsonc` 是否通过 `enabled_providers` / `disabled_providers` 遮蔽了该服务商。
- **SwapBay + Magpie 组合**：执行 `magpie provider add swapbay ...` 一次注册后，即可由 **Magpie** 承接 Anthropic `/v1/messages` 与 OpenAI Responses `/v1/responses` 协议转换，直接让 **Claude Code** 与 **Codex** 共用 SwapBay 的单个本地端口。

## 环境变量配置

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `SWAPBAY_CONFIG` | `~/.config/swapbay/config.json` | 配置文件路径 |
| `SWAPBAY_HOST` | `127.0.0.1` | 监听地址 |
| `SWAPBAY_PORT` | `4375` | 网关与界面端口 |
| `SWAPBAY_DEMO` | `0` | 设为 `1` 进入纯内存 128 GB 演示沙盒 |
| `SWAPBAY_STATE_DIR` | `~/.config/swapbay/state` | 运行状态、日志与权重覆盖目录 |

示例配置见 [`config/swapbay.example.json`](config/swapbay.example.json)。

## 常用命令

```text
swapbay up [--config PATH] [--port 4375] [--demo]       启动网关与交换台界面
swapbay demo [--port 4375]                              启动纯内存 128 GB 演示模式
swapbay scan [--write] [--output PATH] [--json]         只读扫描内存、引擎、权重与客户端
swapbay status [--port 4375] [--json]                   查看当前激活舱位与冷却状态
swapbay switch <lane> [--force] [--wait] [--port 4375]  切换互斥重型舱
swapbay connect <pi|opencode|magpie> [--dry-run]        预览、接入、检测或回滚客户端
swapbay doctor [--config PATH] [--port 4375] [--json]   检查 Python、lsof、配置、启动命令与保护锁
```

## 参与共建

- 如果你的 Mac 上某款引擎安装目录未被 `swapbay scan` 自动发现，欢迎脱敏后提 Issue。
- 欢迎补充更多本地推理服务适配器或示例配置（如 `llama-server`、`vllm-mlx`）。
- 欢迎反馈不同屏幕尺寸下的排版与交互体验。

## 路线图

- [ ] Homebrew 安装源
- [ ] 启动重型舱前的内存水位预警阈值配置
- [ ] 内置跨舱 `tok/s` 与首字延迟对比基准
- [ ] 支持 Linux ROCm / CUDA 进程组管理

## 开源协议

MIT — 详见 [`LICENSE`](LICENSE)。
