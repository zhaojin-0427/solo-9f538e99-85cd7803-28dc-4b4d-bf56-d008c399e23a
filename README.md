# 合照竖版封面

用 Flask 做的单张合照出图页：上传一张 PNG 合照，框出人物并标记谁同意公开，选一位已授权的人，找出**面积最大、整像素、完整保留选中人物、且不碰到任何未授权人物像素**的 4∶5 竖版裁框；确认后生成固定链接，读者打开即可取到裁出的 PNG。

## 快速开始

### Docker Compose（交付方式）

```bash
docker compose up --build       # 默认 http://localhost:8000
```

所有状态（SQLite、原图、裁图缓存）在 `photo-data` 卷中，容器重启后继续按已保存的授权取图。可用 `PORT`、`SECRET_KEY` 环境变量覆盖。

### 本机运行

```bash
python3 -m pip install -r requirements.txt
DATA_DIR=./data flask --app app run --port 8000
```

生产式本地启动（与 Docker 一致）：`DATA_DIR=./data gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 app:app`

## 页面与接口

| 路径 | 作用 |
| --- | --- |
| `GET /` | 上传页 |
| `POST /upload` | 接收 PNG（单帧，宽高 ≤ 6000 px） |
| `GET /photo/<manage_key>` | 框选、授权、找框、发布（管理入口，密钥不可猜） |
| `POST /api/photo/<manage_key>/boxes` | 保存至多 20 个整像素人物框与授权；新框 `id` 传 `null` 并带请求级 `client_id`，回执原样回带以便前端接上正式编号 |
| `POST /photo/<manage_key>/boxes/<id>/revoke` / `grant` | 撤回 / 恢复某人的公开授权 |
| `POST /photo/<manage_key>/preview` | 以某位已授权者为题找最大 4∶5 裁框 |
| `GET /preview/<preview_key>` | 预览与发布确认页 |
| `POST /preview/<preview_key>/publish` | 按**当前**授权复查后生成固定链接 |
| `GET /s/<link_key>` | 读者入口：直接返回裁好的 PNG |
| `GET /s/<link_key>/view` | 读者网页版（带下载按钮） |
| `GET /healthz` | 健康检查 |

## 裁框算法

- 只在 `width = 4k, height = 5k`（k 为整数）的尺寸里找，边长天然是整像素，比例精确。
- 选中人物的框必须被裁框完整包含；每个未授权人物框内的像素都不能被覆盖（框的边可以贴合，重叠半开区间即判为冲突）。
- **不逐像素试位置**：对给定 k，每个未授权框会排除掉一块“左上角位置”矩形；把这些矩形并起来做一次扫线（最多 2n 条 x 边），就能得到所有合法位置区域，复杂度与图片边长无关。
- k 的可行性是单调的（合法的大裁框里必含合法的小裁框），因此在 `[最小可行 k, min(W/4, H/5)]` 上二分，再在有解的最大 k 上选离“居中于选中人物”最近的位置。
- 放不下时页面直接给出原因（人物框过大 / 被未授权人物挡住），不会生成预览。

## 授权与旧链接的一致性

- 发布时复查：预览若覆盖了后来撤回授权的人，`publish` 会被拒绝，旧预览图也返回 409。
- 读者每次打开链接都会**用当前数据库里的授权与人物框重新验证**（选中人仍授权、裁框仍完整包含他/她、不碰任何当前未授权框），通过才读图，否则返回 410 并解释原因。
- 裁图 PNG 有按 key 命名的磁盘缓存，但缓存只在验证通过后读取，撤回授权不会因为缓存而继续供图。
- 已发布链接依赖的人物框不允许直接删除（否则就无法再按授权复查），必须保留框并取消“同意公开”。

## 测试

```bash
python3 -m pytest -q                 # 36 项：几何 / 流程 / 撤回 / 重启 / 像素级 / client_id 回执
bash tests/run_browser.sh            # 真实 Chromium 走一遍完整流程（需要 playwright）
bash tests/run_editor_save.sh        # 保存回执与编辑并发：拖框途中回执、等待期增删改、拒绝后重试
```

浏览器检查需要一个 Chromium。`tests/run_browser.sh` 会自己起 gunicorn（两个 worker，验证跨进程会话），浏览器依赖可用 `npx playwright install chromium` 安装；本机缺少系统库时可把它们解到 `/tmp/browserlibs` 并用 `LD_LIBRARY_PATH` 指过去，脚本会自动识别该目录。

`tests/browser_check.mjs` 会依次验证：上传、拖框取整像素、保存、找框（断言确切的裁框尺寸与位置 `1260×1575 @ (0, 25)`）、发布、读者取 PNG、像素比对、撤回后 410、重新授权后 200、20 人上限、放不下时的提示。截图输出在 `tests/artifacts/`（已在 gitignore 内）。

`tests/editor_save_check.mjs` 专门覆盖编辑器的保存并发：点保存只提交当时的快照、回执到达时不覆盖等待期间的改动、拖到一半的框在回执后仍能继续拖、新框经 `client_id` 接上正式编号并在后续保存中更新同一行、等待期删除的框不会随回执复活、有未保存或在途保存时拦住找裁框、服务端 409/500 时保留草稿并可重试。

## 已知限制

- 单进程本地存储：SQLite + 本地磁盘，没有做多实例共享存储。
- 管理入口靠不可猜的 `manage_key` 保护，没有账号体系；任何人拿到该链接都能改授权。
- 没有清理/删除整张合照的入口，也没有裁图缓存的过期回收。
- 上传有 160 MB 体积上限与 6000 px 边长上限；超大图片的裁图请求会在请求内完成，没有队列。
