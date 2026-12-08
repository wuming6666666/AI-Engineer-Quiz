# 提交说明：素材检索与导出

## 仓库信息

- Fork：https://github.com/wuming6666666/AI-Engineer-Quiz
- 分支：`feature/material-search-export`
- 最终 commit SHA：见本次交付信息。

## 完成内容

Library 页面支持组合使用关键词、集合、素材类型、包含标签和排除标签筛选。包含标签必须全部匹配；素材只要带有任一排除标签，就会从结果中移除。Collections 列表中的 `Other (unassigned)` 用于筛选未加入任何集合的素材。修改筛选条件后会回到第一页。

结果列表每页显示 20 个素材，使用数字页码，并固定在视口底部显示分页栏。创建时间相同时，以素材 ID 作为稳定的次排序键。Upload 按钮位于 Library 标题旁的排序控件区域；原来右上角 Upload 的位置改为 Export CSV。导出按钮只在 Library 页面显示，导出全部匹配记录，并沿用当前筛选和排序条件及现有登录凭证。导出内容只有信息清单，不包含素材文件。

CSV 至少包含 `uuid`、`title`、`description`、`filename`、`media_type`、`tags` 和 `created_at` 字段。`tags` 单元格使用 JSON 数组，例如包含 `approved` 和 `campaign` 的数组。CSV 使用带 BOM 的 UTF-8 编码及标准 CSV 转义，支持中文、逗号、引号和换行。即使没有匹配结果，也会输出表头。

其他界面调整包括：将 Reference tags 移到标签筛选旁边并设为可折叠；让 Dashboard 统计跟随当前筛选；把 Users 和 Audit log 放进右侧 Admin 抽屉；将管理员姓名和角色合并显示，避免重复。列表加载失败时会清空旧结果并显示错误提示。修改素材信息或标签后，页面会刷新结果，后续搜索也会使用更新后的索引。

## 运行与验证

在仓库根目录安装开发依赖，并在全新的数据目录中生成演示素材：

```bash
uv venv --python 3.12
uv pip install -e '.[dev]'
uv run --no-sync python -m keepstack seed
uv run --no-sync python -m keepstack
```

打开 <http://localhost:8000>，使用本地演示账号登录（`admin` / `admin`）。Seed 命令会生成 24 个素材和 3 个集合。运行自动化测试：

```bash
uv run --no-sync python -m pytest -q
```

最近一次测试结果：**29 passed，2 skipped**。跳过的测试需要本地视觉模型或 Tesseract。另有 3 条依赖项弃用警告，来自现有的 Starlette/httpx TestClient 集成和 FastAPI 启动事件处理方式。

新增的验收测试覆盖组合筛选、未归入集合的素材、23 条结果跨页及相同时间戳排序、非法分页参数、CSV 与列表结果和顺序一致、CSV 特殊字符和空结果、登录鉴权，以及修改标题／描述／标签后的查询和导出。测试使用生成的图片和临时 SQLite 数据目录。

## 浏览器手动检查

自动化测试覆盖后端和 API 行为，不会自动操作浏览器。提交评审前建议在浏览器确认以下项目：

1. 选择集合和素材类型，再设置包含和排除标签；确认素材列表及生效条件提示随之更新。
2. 搜索关键词、切换排序并使用数字页码翻页；确认修改筛选或排序后回到第一页。
3. 在匹配结果超过一页时导出；打开 CSV，确认全部结果均已导出，且中文、逗号、引号和换行内容正确。
4. 修改素材标题、描述和标签，再用新内容搜索并重新导出，确认结果使用了修改后的内容。
5. 确认 Dashboard 统计会跟随当前搜索筛选变化。
6. 确认 Library 工具栏中的 Upload 可以打开上传界面，Reference tags 可以在标签筛选旁展开和收起。

## 实现取舍与限制

- 每页固定显示 20 个素材，减少过多翻页，同时保留网格浏览空间。
- `tags` 在 CSV 单元格中以 JSON 数组编码，避免多个标签的边界不清。
- 导出采用分批流式读取，但多个批次之间不建立数据库快照；题目不要求跨请求快照一致性。
- 当前界面不提供语义搜索入口；本题只验收关键词搜索。
- 浏览器交互仍需手动检查，未增加浏览器自动化依赖。
- 提交评审时请使用本次交付信息中给出的最终 commit SHA。
