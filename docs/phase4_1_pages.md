# Phase 4.1 · GitHub Pages Showcase

2026-12-02 完成 ContextGuard V1 静态展示站。使用 HTML、CSS 和原生 JavaScript，无前端构建依赖。相对资源路径适配 GitHub Pages 项目子路径。完整工作台继续使用独立的 Streamlit + FastAPI 入口。

## 本地预览

在仓库根目录启动只服务展示目录的 HTTP 服务器。

```powershell
python -m http.server 8000 --bind 127.0.0.1 --directory site
```

打开 [本地展示站](http://127.0.0.1:8000/)。本地真实工作台见 [演示指南](demo_guide.md)。

## 交付与证据

- 首页含项目与机制对照、六个交互场景、可点击架构图、九张工作台实录、验证结果及本地运行指南。
- [回放数据](../site/assets/data/replays.json) 从 [Phase 4 验收](phase4_v1_release.md) 所引用的真实浏览器检查点、SQLite 分块及可观察 JSONL 事件提取。问答保留文字和业务时点，Trace 保留经过选择的真实步骤序号与事件名。历史拒答摘录的是结果摘要。展示站完全在浏览器播放静态数据。
- 知识更新通过确定的浏览器状态机重现。首轮问答 4/5 时发布按钮禁用，重审 5/5 后可推进发布。回放包含审批前 120 元、新版 150 元、历史 120 元、用户增长首购券 20 元、回退后 120 元。历史拒答和独立会话成功均可在历史场景中查看。
- 权限场景使用实际 API 验收的 403/404 摘要和本地身份切换。受限项目原文与其检索片段未进入静态包。知识更新中的 20 元是经过筛选的答复摘要场景。
- [验证指标](../site/assets/data/metrics.json) 采用 [Phase 4 验收](phase4_v1_release.md)、评测中心和先前开发 Pilot 的口径。17 项发布条件来自本阶段任务提供的验收口径，现有 Phase 4 报告未提供独立逐项清单。209 项是离线工程套件结果。四方法仅完成单题开发 Pilot，正式 Benchmark 区域保留为待运行。
- 九张素材均为真实 Edge 截图的派生图。源素材来自本机 Phase 4 浏览器验收。截图只保留与展项相关的主体，裁掉身份侧栏、未选用的知识目录条目、评测样本及运行绑定信息。Evidence、Trace、门禁和回退图遮蔽部分运行标识及指纹。所有图片重新编码为 WebP。

## 浏览器与保密验收

Edge 验收覆盖 1440×1050 桌面和 393×852 触控视口。检查了主导航、架构模块、六个场景、证据弹窗、九张图集图片、JSON 读取，以及门禁拦截、发布、回退和重置。站点根路径与 `/ContextGuard/` 项目子路径均已验证，浏览器没有记录控制台错误或资源 404。验收截图保存在本地忽略目录 `results/phase4-1-pages/`。

本地执行工作流的打包步骤，产物仅含白名单中的 17 个 `site/` 文件。文本和资源审查覆盖凭据、个人信息和绝对路径，同时检查了图片可见文字与元数据。页面通过 CSP 限制资源与连接为同源。演示数据只包含合成事实、精选证据节选、可观察事件和聚合数字。产物不含完整测试集、原有工作台源码、内部材料或运行工件。

本阶段用 0 次真实 LLM 请求。核心源码、提示词、评分逻辑、固定数据、真实运行归档及 `v1.0.0` 保持原状。基线提交为 `85d3095a0127d376d584d90ffa41cf32434e92e3`。

## GitHub Pages 状态

- 远端验证仓库为 Private，默认分支为 `main`。`has_pages=false`，Pages 查询返回 404，暂无发布源与网站。Actions 已开启并允许所有 Actions，默认工作流 Token 权限为只读。
- 当前登录的只读用户接口未返回账号计划，私有仓库的 Pages 资格待在 GitHub 账户计划或仓库 Pages 设置中确认。[GitHub Pages 的方案与可见性规则](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)
- [官方 Pages 工作流](../.github/workflows/pages.yml) 仅接受 `main` 的手动触发且要求勾选发布授权确认。关闭自动启用 Pages。打包任务仅有 Contents 和 Pages 读权限，部署任务仅有 Pages 与 OIDC 写权限。
- 待比赛允许公开本展示内容且已确认发布权限和 Pages 资格后，在仓库 Settings → Pages 将发布源设为 GitHub Actions，再运行 `Deploy ContextGuard Showcase`。以工作流输出的 URL 为准。默认预期路径为 `https://auutuumn222.github.io/ContextGuard/`，应实际打开并检查交互和资源。
- 如果私有仓库的当前计划不具备 Pages 资格，可在获得公开授权后建立独立的公开展示仓库。只同步已审查的静态白名单和展示部署工作流，保留原源码仓库为 Private。
