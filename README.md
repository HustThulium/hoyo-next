# HoYo Next

米游日程管理工具 · v0.1.0 开发预览

先安排各游戏的版本更新日，再选择版本补齐前瞻、立绘和卡池。当前提供单管理员后台，默认没有公开数据入口。详见[需求与版本计划](docs/design.md)。

## 本机预览

需要 Docker 和 Compose v2。在仓库目录为这个实例生成独立的 Django 密钥并保存到本地环境配置。以下示例使用 POSIX Shell、OpenSSL 和全新目录。不要覆盖已有配置。

```sh
umask 077
test -e .env || (printf 'HOYO_SECRET_KEY='; openssl rand -hex 48) > .env
docker compose build
docker compose run --rm app python manage.py migrate
docker compose run --rm app python manage.py createsuperuser
docker compose up -d
```

访问 [排期工作台](http://127.0.0.1:18741/hoyo_next/admin/)。端口只绑定回环地址。仅在可信单人预览环境可选择在首次启动前设置 `HOYO_SETUP=1`，以网页创建第一个管理员代替命令行创建。未初始化期间可以访问此入口的人都能创建第一个管理员。已有账号时入口关闭。不要将首次设置入口通过反向代理开放。

可设置 `PYTHON_IMAGE` 指定 Python 3.12 基础镜像。如构建机器无法访问 PyPI，可以先在联网机器执行 `python -m pip download --only-binary=:all: -r requirements.txt -d wheels`，将下载目录带入构建环境。请使用与容器兼容的包。镜像内应用进程使用 UID 10001。

## 操作顺序

1. 选游戏，进入“安排版本”。输入首版和日期，向后生成 5 个版本，必要时在预排表校正版本号或持续周数。预览后确认保存。向后生成数设为 0 可只录入首版。
2. 在“基础配置”检查各游戏的模板。随库提供的是同一组**演示偏移量**，请根据各游戏调整。规则调整用于新生成项，保留已生成的日程。
3. 选择“补关联事件”，勾选版本与模板，未排下一版时下半池可能显示结束待定。以后续排会自动补齐。相同模板项不会重复生成。
4. 点击版本调整持续天数或点击事件编辑。移动本版会调整与上一版的间隔。修改本版持续天数会调整下一版。锁定的时间保持原日期并提示冲突。解锁保存后按现有规则重算。
5. 单独新增时选择总次数和天数间隔。取消事件保留记录，可恢复，保留其下游时间依据。发布标记目前只存储，不会对外发送数据。

所有时间按北京时间维护。提交前预览有效期 15 分钟。输入、数据或推算结果有变化请重新预览。已发生的时间默认保留。角色和标签按逗号或顿号分隔。

### 在列表中快速维护

- 点底部的圆圈加号，预览接续本游戏末版的一次更新。默认沿用上次间隔（首版后按 42 天）、版更时刻和末版未取消的关联事件规则。可改版本号、日期和时刻，也可以去掉不需要的关联项。保存后定位到新版本。新事件都是未锁定的预测草稿，不复制上版的角色、标签、备注、链接和手填的固定截止日期。
- 每个版本单独成组。版更置顶，缩进箭头指向本版关联事件。点版本号左侧三角可折叠列表。重复事件按序列归组，单次活动独立显示。
- 点击“预测 / 已官宣”或“草稿 / 已发布”直接保存该项，无需进入编辑页。新官宣默认锁定已知起止时间。改回预测保留时间锁，如需恢复跟随，在编辑页解锁。发布标记不改变时间。
- 勾选单条、点击“选整组”或全选当前游戏。选好要改的状态后点击“应用”，未指定的状态保持原样。折叠不改变选择。已取消的条目不参与。若所选记录已变化，本次整批均不写入，刷新后重试。

## 验证与恢复

```sh
docker compose exec app python manage.py check
docker compose exec app python manage.py test
docker compose exec app python manage.py backup
```

数据库位于命名卷的 `/data/planner.sqlite3`。备份命令使用 SQLite 在线备份并执行完整性校验，输出卷内快照路径。用 `docker compose cp app:/data/backups/具体文件名 ./` 可导出一份快照，另行妥善保管。备份包含用户资料，不要提交到 Git。

升级前导出快照并记录提交号。需回退时，另建目录检出原提交并使用不同 Compose 项目名、独立数据卷和未占用的回环端口。在新卷初始化后、服务未运行时，将原版本快照复制为 `/data/planner.sqlite3`，保证应用用户可读写。检查迁移、登录、事件数量和关联日期后再切换使用。保留原实例数据，避免用旧代码直接打开已升级的数据库。

## 本地开发

Python 3.12 虚拟环境中安装 `requirements.txt`，通过环境变量提供随机 `HOYO_SECRET_KEY`。运行 `python manage.py migrate`、`python manage.py createsuperuser` 和 `python manage.py collectstatic --noinput` 后执行 `python manage.py runserver 127.0.0.1:18741`。使用 `python manage.py test` 运行独立测试库。无需在源代码中填写任何凭据。
