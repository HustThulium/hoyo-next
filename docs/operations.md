# HoYo Next 运行维护

以下命令在项目目录执行，使用 Docker Compose v2 和 POSIX Shell。默认应用容器为 `app`，仅监听回环地址。运行目录和数据卷均按私有资料保管。

## 独立生产部署

生产实例和开发实例使用不同 Compose 项目、端口、数据卷、会话和密钥。以下为首次部署示例，假设代理容器名为 `web-nginx`。仓库目录需要独立的 `.env`，先按 README 生成新密钥。不要覆盖原实例配置。

1. 创建专用 Docker 网络 `docker network create hoyo-production`，将代理接入 `docker network connect hoyo-production web-nginx`。只需执行一次。核对代理在此网络中的 IP。
2. 在生产实例配置 `HOYO_PORT=18742`、`HOYO_HOSTS=站点域名,127.0.0.1` 和 `HOYO_API_TRUSTED_PROXIES=代理在专用网络中的IP`。管理页经 SSH 隧道访问本机 HTTP 回环端口，使用 `HOYO_HTTPS=0`。公网仅通过 HTTPS 反向代理访问公开页面，禁止转发管理请求、Cookie 和认证头。代理覆盖 X-Real-IP。开发与生产实例的会话名不同。
3. 下文用 `prod` 指代生产 Compose 命令。这里的覆盖文件关闭首次设置页，将后台限制在回环主机名，设置自动重启及网络别名 `hoyo-public`。数据库存放在卷内 `/data/live`，备份位于 `/data/live/backups`。以下命令用于空白实例。

```sh
prod() { docker compose -p hoyo_prod -f compose.yaml -f compose.production.yaml "$@"; }
prod build app
prod run --rm --no-deps app python manage.py migrate --noinput
prod run --rm --no-deps app python manage.py createsuperuser
prod up -d --no-build app
```

4. 若迁移已有实例，先在旧实例生成快照。优先在独立目录演练，恢复前勿在新卷中初始化数据库。可用 `prod run --rm --no-deps -e HOYO_DATA=/tmp -v /secure/export:/seed:ro app python manage.py restore_copy /seed/快照目录 /data/live` 恢复至新卷，核对快照中的账号、排期和统计范围后再启动。首次正式迁移仅保留排期库中的业务数据及账号，排除会话和开发访问统计。
5. 主站代理到 `hoyo-public:8000`，仅允许时间线、所需静态文件、公开查询和文档。检查域名、TLS、反向代理、后台隔离以及本机转发登录。运维时将下文的 `docker compose` 替换为 `prod`，卷内快照路径替换为实际路径。更新服务前先备份，保留原版本镜像及原卷。

## 日常检查

v1.3.1 的时间线在原路径 `/hoyo_next/` 接收匿名反馈。该路径允许 GET、HEAD 和 POST。代理需保留浏览器的 Host（含非默认端口）、Origin、Content-Type 和 X-HoYo-Feedback，覆盖 X-Real-IP 和 X-Forwarded-Proto。代理终止 HTTPS 时将其直接连接地址填入 `HOYO_API_TRUSTED_PROXIES`。继续清除 Cookie 和认证头，不开放跨域提交或 `/hoyo_next/admin/feedback/`，不要记录请求正文。

表单要求同源 Origin、`X-HoYo-Feedback: 1` 和 JSON，请求体上限 32 KiB。每个地址每自然分钟最多尝试 5 次，两个模式共用额度，独立于查询 API。检查提交失败时先核对代理协议和 Host（403）、正文长度（400 或 413）、条目状态（409）及限流（429）。限流库异常时返回 503。用隔离副本验证成功提交和处理，在线可用空正文确认 400，不必向收件箱写入测试数据。

若代理按路径逐项放行，v1.3.0 需新增精确路径 `/hoyo_next/api/v1/codes`，保留查询参数。上线后从中文文档的「兑换码」页签测试游戏多选和分页，核对与时间线相同的可用范围、Swagger、OpenAPI、条件请求和后台统计。管理路径 `/hoyo_next/admin/codes/` 仍须隔离。

同时放行单个静态文件 `/hoyo_next/static/planner/redeem.woff2`。确认响应为 `font/woff2`，在时间线展开含英文字母或数字的兑换码并验证混排和复制。字体子集已随仓库提供，构建时无需另行下载。

```sh
docker compose ps app
docker compose exec -T app python manage.py check
docker compose exec -T app python manage.py migrate --check
docker compose exec -T app df -h /data
docker compose logs --since 24h app | grep -E 'snapshot_|counter_failed|report_unavailable'
```

工作台「访问统计」底部显示最近一次完成校验的自动备份时间。请求日志记录接口名、状态码和耗时，`counter_failed` 表示单次计数失败，`report_unavailable` 表示汇总不可读。检查数据卷空间、权限及锁等待。Compose 的应用日志按每个文件 10 MiB、最多 3 个文件轮转。排障时请勿公开完整日志、快照或环境配置。

## 快照

- 排期库为 `/data/planner.sqlite3`，其中含用户、日程、标签、回收站、修改历史、兑换码和私有留言。统计库 `/data/stats.sqlite3` 首次计数时生成。统计备份默认关闭，在「访问统计」底部切换，下一次自动及手动备份生效。开关保存在数据卷 `/data/backup-stats`，无需重启，不影响统计采集、日程备份或已有快照。设置文件不随快照恢复，新卷需要重新设置。限流库是临时状态，不纳入快照。
- 默认容器入口在完成迁移后同时启动 Web 服务及 `autobackup`。每天北京时间 04:00 起检查当日快照，错过整点后当天启动可以补做。同日已有完整快照则跳过。任务异常记录 `snapshot_failed`，5 分钟后重试。跨日无法补回停机期间的历史状态。可在环境中设置 `HOYO_BACKUP_HOUR` 为 0 至 23。单独运行 Django 开发服务时需另行启动该管理命令。
- 在线逐库复制，先校验必要表、完整性和外键，再记录 SHA-256 并在同一文件系统内改名。两个数据库的快照时点可能略有差异。自动目录名为 `auto-YYYYMMDD`，手动目录名以 `manual-` 开头。手动备份不占用当天自动备份。保留至少 64 MiB 额外空间，空间不足时备份失败。
- 快照保留在同一卷中，不提供磁盘损坏保护。定期导出至独立存储，检查磁盘空间及恢复可用性。程序不自动清理历史快照。图标、站点配置及部署密钥应另行安全保管。

手动备份及导出到预先准备好的私有目录，实际目录替换下例的 `/secure/export`。

```sh
snapshot=$(docker compose exec -T app python manage.py backup) || exit 1
docker compose cp "app:$snapshot" /secure/export/
```

## 隔离恢复演练

将下例路径替换为卷内的完整快照目录，或迁移 0005 的 v0.4.0 单文件备份。命令只在一次性容器的临时目录创建副本。新格式须保留整个目录和清单。若源文件被改动、文件缺失或目标已存在，恢复命令会拒绝继续。

```sh
docker compose run --rm --no-deps -T -e HOYO_DATA=/tmp app sh -ec '
  python manage.py restore_copy /data/backups/auto-YYYYMMDD /tmp/rehearsal
  export HOYO_DATA=/tmp/rehearsal
  python manage.py migrate --noinput
  python manage.py check
  python manage.py migrate --check
  python manage.py shell -c "from planner.models import Event, ChangeBatch; print(Event.objects.count(), ChangeBatch.objects.count())"
'
```

核对快照时间、日程数量、关联日期及历史，统计库存在时还应核对请求量。恢复后先在独立环境测试登录、时间线、API、后台和再次备份，再考虑正式切换。不要将演练用的临时目录当作持久数据卷。

v1.3.0 新增迁移 `0006_redeem_code`。旧快照可以先恢复再迁移，首次升级后兑换码表为空。升级后的快照额外检查该表存在。核对原业务表摘要时单独记录新增表数量，后续升级应将兑换码纳入摘要。访问统计开关不影响兑换码备份。确认管理页仅限后台，公开时间线不应显示草稿、未生效、过期或下架的码及后台来源。

如需回退至 v1.2.0，先备份最新数据库，在隔离副本复验旧镜像可读写原排期，并暂停涉及游戏删除的操作。旧应用无法管理兑换码。保留新增表和迁移记录，不逆向执行 0006，以免丢失已录入的码。

v1.3.1 新增迁移 `0007_feedback`。从 v1.3.0 升级时核对包含兑换码在内的原业务表摘要，新反馈表应为空。升级后的快照同时检查反馈表，后续版本将其纳入摘要。回退至 v1.3.0 前备份最新数据，在隔离副本验证旧应用，保留反馈表和迁移记录，勿逆向执行 0007。回退期间无法接收或处理留言，避免物理删除有关联的事件或兑换码。

## 升级与回退

1. 记录原提交、镜像和迁移状态，给当前运行镜像保留独立标签。运行手动备份，导出快照。若当前仍为 v0.4.0，备份命令输出单个排期库文件路径。
2. 在目标提交构建镜像，执行 `docker compose build app` 和 `docker compose run --rm --no-deps -T app python manage.py test --noinput`。在快照副本演练迁移，验证排期、历史与统计。不在运行中的原库试验逆向迁移。
3. 获得重启授权后，确认没有并发编辑，再次备份。用 `docker compose up -d --no-deps --no-build app` 仅更新目标应用。复查容器状态、迁移、日志、日程页、管理员登录、文档、API 和访问统计。
4. 如需回退，先保留当前镜像、数据和升级后新增的修改。v0.4.0 与 v0.5.0 共用迁移 0005，旧版本忽略独立统计库。可在独立目录检出原提交并以不同 Compose 项目名、独立卷和未占用端口验证。恢复到持久卷时，可在该卷下指定一个尚不存在的目录给 `restore_copy`，再把该实例的 `HOYO_DATA` 指向恢复后的目录。确认容器用户 UID 10001 可读写。
5. 确认数据兼容且获准重启后，再切回原版本镜像。若数据结构不兼容，先核对并补齐快照之后的修改，再切换到已验证的新卷。保留原卷及快照，禁止用旧镜像直接打开不兼容的数据。
