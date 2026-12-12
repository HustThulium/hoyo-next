# 第三方资源说明

HoYo Next 为个人维护的非官方项目，与米哈游及相关游戏运营方无隶属关系。游戏名称、商标和图标归各自权利人所有。本站使用游戏图标以区分对应的游戏。公开仓库不包含这些图标，独立部署时默认显示游戏名称首字。

本项目的 MIT 许可证适用于项目自有代码。第三方依赖及其资源沿用各自的许可证。Python 依赖及固定版本见 [requirements.txt](requirements.txt)。部署镜像通过软件包安装依赖，保留各软件包附带的许可证。

- [Django](https://github.com/django/django) 提供 Web 框架和管理页面。
- [Django Ninja](https://github.com/vitalik/django-ninja) 和 [Pydantic](https://github.com/pydantic/pydantic) 提供 API 与数据校验。Swagger UI 静态资源随 Django Ninja 提供，参见 [Swagger UI](https://github.com/swagger-api/swagger-ui)。
- [Gunicorn](https://github.com/benoitc/gunicorn) 和 [WhiteNoise](https://github.com/evansd/whitenoise) 分别提供应用服务与静态资源服务。
