# 照片管家（Photo Butler）

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-2ea44f?style=flat-square)
![Offline](https://img.shields.io/badge/Network-100%25%20Offline-d97706?style=flat-square)
![Version](https://img.shields.io/badge/Release-v1.0.1-f59e0b?style=flat-square)

面向 **RAW+JPG 摄影爱好者** 的 Windows 本地存储治理与工作流管家。  
不联网、不上传云端、不锁死私有目录；把「**插卡导入 → 核实删卡 → 极速选片 → 零空间硬链接精选 → 旅游回忆相册 → 台账保护清理孤立 RAW**」串联成一个**省硬盘、不误删**的本地闭环。

![照片管家工作台](docs/ui-dashboard.png)

---

## 为什么做这个工具

大多数看图器或图库管理软件（例如 Lightroom、DigiKam 或各类 AI 选片器）都在解决“怎么看图、怎么修图”，但很少管**拍完回家后几百 GB 的 RAW 怎么不把硬盘撑爆**：

- 旅游拍了 800 张 `RAW + JPG`，其实只有 40 张值得进 Lightroom 精修，剩下 760 张只留直出 JPG 纪念就够了——手动把不需要的 `.NEF` / `.ARW` / `.CR3` 挑出来删掉极其繁琐；
- 好不容易删掉多余 JPG 后想写个脚本扫“没有同名 JPG 的孤立 RAW”，又怕把以前**原本只拍了纯 RAW** 的底片或跨年份同名的 `DSC_0001` 一锅端；
- 挑出来的“精选”要是复制一份进待修目录，硬盘空间直接翻倍；修完导出成品后，直出 JPG 和精修成品散落两处，发朋友圈或打包分享前还要重新翻目录瘦身。

**Photo Butler 专攻这段存储生命周期闭环**：不做修图器，也不抢外部 AI 选片器的饭碗——你可以直接用内置选片室快速筛片，也可以通过双向 `.xmp` 侧车接住 Lightroom / FastRawViewer / `lap` / `facet` 的星标结果，交由照片管家完成最脏最容易误删的**硬链接分流、回忆归档、成片回流替换、安全删卡与孤立 RAW 清理**。

---

## 核心功能亮点

### 1. 按日期智能导卡 + 卡内源片指纹核实与五重安全删卡
- **自动识别存储卡**：插入相机存储卡自动识别 `DCIM`，按 EXIF 拍摄时间与可调间隔自动拆批预览，支持行内编辑拍摄地点名。
- **去重与双份备份**：基于文件大小 + 首尾 `256KB` `quick_hash` 去重，支持复制后校验与可选第二块硬盘同步备份。
- **安全删卡闭环**：导卡预览页可一键「**核实卡内已存照片**」，导入完成后可一键「**清理卡里已导入源片**」：
  - 按图库文件大小桶初筛 + 首尾 `256KB` 指纹实盘比对，区分「电脑图库实盘已有（默认勾选）」与「台账曾导入但电脑已删除（默认不勾）」；
  - 五重护栏：仅按后端登记的单文件白名单精确删除，绝不碰 `DCIM` 等文件夹结构与非媒体文件；本地磁盘走回收站，无回收站存储卡必须勾选红色不可恢复确认框；清理后输出 `.photo-butler/reports/源卡清理清单_*.txt`。

![核实与清理卡内已存照片](docs/ui-import-verify.png)

### 2. 沉浸式暗色选片室 + 双向 XMP 星级互通
- **防误删三分类与结算三选一**：支持 `1/P` 精修、`2/J` 只留 JPG、`3/X/Del` 废片；结算时**未标记照片提供三选一（默认「暂时不动」）**，避免误操作。
- **HDR 包围曝光保护**：根据焦距/光圈一致与 EV/快门阶梯自动识别 AEB 序列，按 `B` 键连拍留优时弹出二次确认，防止误删合成底片。
- **自动场景分段**：按拍摄时间间隔自动切分场景，网格模式支持按场景跳看与整段未标批量「只留 JPG」。
- **常驻 `XMP ▾` 工具与独立 0~5 星实时读写**：
  - 既可从已有 `.xmp` 侧车读取星标/色标一键预填三分类，也可将三分类批量导出为 `.xmp`；
  - 支持用 `Shift + 1~5`（`Shift + 0` 清星）直接点击或按键实时无损更新 `.xmp` 星级，保留原有 `crs:*` Lightroom 调色字段并同步更新精选目录副本。
- **暗房级看图辅助**：提取 RAW 内嵌 JPEG 秒开，`Ctrl + 滚轮` 以鼠标为中心无级缩放，2~4 图并排同步放大、**1:1 局部视野拉普拉斯锐度对比**、全量 EXIF（含 Nikon MakerNote 镜头识别）、RGB 直方图与过曝/死黑警示及后期建议。

![沉浸式选片室](docs/ui-cull-v2.png)

### 3. 硬链接零空间流转 + 旅游回忆相册与成片画廊
- **0 额外空间精选**：标记「精修」的照片通过同盘 NTFS 硬链接进入精选目录，不占双倍硬盘空间；标记「只留 JPG」的自动把 RAW 移入回收站，保留直出 JPG 归档进回忆相册。
- **成片自动回流对比**：后期导出到成片目录后，可在回忆相册一键「**同步成片**」，按基名与跨年份防撞号规则用精修成品自动替换回忆里的未修相机 JPG（绝不修改原片），并在灯箱支持 **`\` 一键「原片 vs 成品」实时对比**。
- **轻度瘦身打包 ZIP**：分享或备份整趟旅游相册时，可一键轻度瘦身打 ZIP（默认长边 `2560px` / 画质 `82%` / 保留 EXIF 与 ICC，精修成品默认保留原分辨率），先执行 `testzip()` 校验完整性再落盘。

![回忆相册与成片管理](docs/ui-memories.png)

### 4. 台账防误删护栏 + 本地安全架构
- **SQLite 配对台账**：记录历次导入与双拍配对关系，清理孤立 RAW 时严格区分「原本只拍纯 RAW（受保护）」和「双拍删过 JPG 留下的 RAW」，并防跨年份 `DSC_0001` 同名误判。
- **回滚保险箱**：每次结算与孤立 RAW 清理前自动滚动备份 `ledger.db`、选片标记与回忆元数据（保留最近 5 份），所有回收站删除附带可追溯 CSV 清单。
- **本地隔离与防断连保活**：仅监听 `127.0.0.1` 随机端口，采用 `Host` 白名单 + 随机 token + `HttpOnly` Cookie 校验；通过 `/api/events` SSE 长连接实时保活，防止浏览器切到后台休眠节流引发误退出。

---

## 图库目录结构

首次启动会弹出新手引导窗口，让你选择自己的图库根目录（四层子目录名称支持在引导页或「设置」中自定义）：

```text
<你的图库根目录>/
  原片/2026/2026-05-01_Coastline_Sunrise/  ← 相机底片真身（JPG + RAW）
  精选/2026-05-01_Coastline_Sunrise/       ← 待修照片（同盘 NTFS 硬链接，0 额外空间）
  成片/2026-05-01_Coastline_Sunrise/       ← Lightroom / Capture One 导出的精修成品
  回忆/2026/2026-05-01_Coastline_Sunrise/  ← 完整旅游 JPG 相册（留念 JPG + 精修成品，支持瘦身打 ZIP）
  .photo-butler/                           ← SQLite 配对台账、选片标记、滚动备份与清理清单
```

> **提示**：你的照片始终以常规文件夹明文存放，没有任何私有加密打包目录——哪怕删掉程序和 `.photo-butler/`，所有原片、精选、成片和回忆文件夹依然完全独立可用。

---

## 快速开始

### 方式一：下载绿色便携版（推荐普通用户，无需安装 Python）
1. 前往本仓库 [Releases](https://github.com/OrangeTree799/photo-butler/releases) 下载最新的 `PhotoButler-v1.0.1-win64-portable.zip`；
2. 解压到任意普通目录（建议避开需要管理员权限的系统目录如 `C:\Program Files`），双击 `PhotoButler.exe` 即可打开独立暗色窗口；
3. **关于 Windows SmartScreen 提示**：由于开源个人工具未购买商业代码签名证书，首次运行可能弹出“Windows 已保护你的电脑”，点击 **「更多信息 → 仍要运行」** 即可（压缩包由本仓库 GitHub Actions 从公开源码自动构建）。

### 方式二：从源码运行（推荐开发者）
环境要求：**Windows 10 / 11**（x64），**Python 3.11+**，本机已安装 Microsoft Edge 或 Chrome。

```bat
git clone https://github.com/OrangeTree799/photo-butler.git
cd photo-butler
pip install -r requirements.txt
python main.py
```

其他常用命令：

```bat
python main.py --check         # 环境、图像依赖与浏览器自检
python main.py --no-browser    # 仅启动本地 HTTP 服务并打印带 token 访问地址
python main.py --merge-ledger  # 合并历史分裂台账（仅旧版迁移需要）
python -m unittest discover -s tests -v   # 运行全部自动化测试
```

---

## 选片室与灯箱快捷键

| 按键 | 作用 | 按键 | 作用 |
|---|---|---|---|
| `←` / `→` 或 `A` / `D` | 上一张 / 下一张 | `1` / `P` | 标为「精修」 |
| `2` / `J` | 标为「只留 JPG」 | `3` / `X` / `Del` | 标为「废片」 |
| `0` | 清除当前三分类标记 | `Z` | 撤销上一步（含整组 `B` 操作） |
| `Shift + 1~5` / `Shift + 0` | 实时读写 `.xmp` 星级（1~5 星 / 清星） | `B` | 连拍组保留当前张，其余标废片（HDR 序列二次确认） |
| `C` | 进入/退出 2~4 图并排对比 | `G` | 网格缩略图与场景分段视图 |
| `Space` / 双击 | 100% 原分辨率缩放切换 | `Ctrl + 滚轮` | 以鼠标为中心无级缩放 |
| `I` / `O` / `H` | 参数面板 / 过曝警示 / 外部看图 | `\`（回忆/成片灯箱） | 切换对比「原片 vs 精修成品」 |

---

## 工程结构

```text
photo-butler/
  main.py                  启动入口、环境自检 (--check)、日志与异常兜底
  requirements.txt         运行时依赖（Pillow, numpy）
  pyproject.toml           项目元数据、ruff 与打包配置
  packaging/               PyInstaller 绿色便携版打包 spec
  photobutler/
    paths.py               源码态 / PyInstaller 打包态路径解析
    fsutils.py             线程安全原子写、quick_hash、硬链接或复制
    config.py              配置读写与自定义四层目录名校验
    exifread_lite.py       纯标准库 EXIF 与 Nikon MakerNote 解析
    xmp.py                 双向 XMP 侧车读写（保留 crs:* 调色字段）
    media.py               媒体分类、可移动存储识别、有界 LRU EXIF 缓存
    importer.py            EXIF 分组、指纹校验导入、卡内已存源片核实与五重护栏清理
    cleaner.py             孤立 RAW 扫描（防跨年撞号）、基线、CSV 清单
    ledger.py              SQLite 配对台账、自动滚动备份与可写回退
    imaging.py             缩略图/预览缓存、RAW 内嵌图提取、锐度与直方图建议
    workspace.py           批次工作台、HDR 识别、场景分段、XMP 星级同步与结算
    memories.py            回忆相册、成片画廊、基名匹配替换、瘦身 ZIP 打包
    stats.py               增量缓存年度快门/机身/镜头/焦段统计
    desktop.py             Edge/Chrome 独立窗口启动、Win32/COM 原生文件框
    jobs.py                后台异步任务管理器
    webapp.py              127.0.0.1 本地 HTTP 服务、三重鉴权与 SSE 保活
    recycle.py             Windows 回收站删除（SHFileOperationW）
    web/                   暗色摄影工作台前端（原生 ES Modules，零构建链）
  tests/                   隔离单元测试与真实 HTTP API 端到端测试
```

---

## 已知限制

- 仅支持 **Windows 10 / 11**（强依赖 NTFS 同盘硬链接特性与 Win32 回收站/文件对话框 API）；
- 面向主流 **RAW + JPEG** 工作流，默认未内置 HEIC/HEIF 解码依赖；
- `CR3` / `RAF` 等非 TIFF 容器若读不到内嵌 EXIF 块时将退回文件修改时间；
- 若在软件外手动移动 `原片\` 文件夹，Lightroom 目录中需人工执行「更新文件夹位置」。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
