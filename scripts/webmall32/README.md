# WebMall 本地四店环境

本入口从[上游 WebMall 仓库](https://github.com/wbsg-uni-mannheim/WebMall/tree/2697d35cdfcfedcf1ade89b7ad86722db8daa8a7/docker_all)取得提交页和 WordPress 配置，从上游备份服务器取得四份 WordPress 卷与四份 MariaDB 二进制备份。店面由 WordPress、WooCommerce 和各店主题渲染。脚本不读取 benchmark 题目、商品标准答案或模型配置。四个店铺使用独立数据库和索引，搜索由各店原始主题和 ElasticPress 插件驱动。

## 启动

在 BrowserOps 根目录运行。使用 Linux amd64、Python 3.12、Docker Engine、curl、gzip 和 Git。无需 Compose。新建私有工作目录，将数据库、店面卷及配置留在仓库外。脚本使用本机端口 18081 至 18085。请为 Docker 镜像、解压数据和首轮索引保留足够空间。若默认网段与现有路由冲突，可以通过 `--subnet` 指定未占用的私有子网。

```bash
set -eu
work=$(mktemp -d)
echo "$work"
export BROWSEROPS_WEBMALL_ROOT="$work/WebMall"
git clone --no-checkout https://github.com/wbsg-uni-mannheim/WebMall.git "$BROWSEROPS_WEBMALL_ROOT"
git -C "$BROWSEROPS_WEBMALL_ROOT" checkout --detach 2697d35cdfcfedcf1ade89b7ad86722db8daa8a7
git -C "$BROWSEROPS_WEBMALL_ROOT" submodule update --init --depth 1 Browsergym
python3.12 scripts/webmall32/local.py "$work/live" --webmall "$BROWSEROPS_WEBMALL_ROOT" --download
python3.12 scripts/webmall32/health.py --output "$work/health.json"
```

已下载备份时可直接使用原有工作目录，省去 `--download`。上游限制同一来源并发下载，八个归档逐个拉取。初次解压前按 SHA-256 校验八份归档和四个配置模板。摘要来自本次下载，用于检测后续的内容变化。若中断，重新执行启动命令继续。可用 `--shops 1` 首先验证一家店。服务、数据目录和端口固定，同时只运行一组。原始备份和恢复后的数据都应保留在本地，不应提交版本库。

## 服务边界

- 四个店面依次通过 `http://localhost:18081/` 至 `http://localhost:18084/` 访问。原始提交页为 `http://localhost:18085/`。主机只绑定 IPv4 回环地址。数据库与 Elasticsearch 仅在专用内部网络，外部无法访问。
- 反向代理只允许 GET 与 HEAD，供检索、比价及查看详情用。该配置不覆盖购物车、结算或登录测试。网页自动化仍需限制可访问域名，拒绝站外资源。
- MariaDB 版本由备份内的 `mariadb_upgrade_info` 确定为 11.4.5。使用该版本的 MariaDB 官方镜像避免新版 Bitnami 镜像跨大版本升级数据库。WordPress 使用上游指定的 Bitnami 镜像，镜像均固定摘要。Elasticsearch 使用上游 8.10.2。本次使用 WordPress 7.2、WooCommerce 9.8.5。运行时禁用自动更新、定时任务与外部 GeoIP 下载。HTML 商品信息与页面布局来自上游备份。
- `health.py` 验证提交页摘要、搜索服务状态、四个店面的 WordPress 安装与商品发布数。索引文档总数包含商品之外的 WordPress 内容，不等于在售商品数量。店铺启动成功和 Agent 完成任务需要分别验证。
- 此处直接使用 Docker CLI 和内网代理，未运行上游 Compose 一键脚本。在本地替换上游 URL 并重建 ElasticPress 索引。单节点仅保存主分片。磁盘低水位、高水位和停止写入阈值分别使用 6、5、4 GiB 剩余空间，仅作用于本项目独立 Elasticsearch 容器。

## 暂停和恢复

```bash
docker ps --filter label=browserops.study=r32
docker ps -q --filter label=browserops.study=r32 | xargs -r docker stop
python3.12 scripts/webmall32/local.py "$work/live" --webmall "$BROWSEROPS_WEBMALL_ROOT"
```

停止后本地数据仍然保留。请使用同一个工作目录恢复。不要使用会移除共享镜像或数据卷的全局清理命令。

### R44 启动配置

新建 WordPress 容器时，部署目录中的上游站点配置仅供当前用户读取。Bitnami 启动所需的两个临时文件由容器每次启动时在私有 tmpfs 中准备，不再另存到宿主机的 private 目录。原始备份、站点配置和工作目录仍需妥善保管。已有容器继续检查原来的整组挂载，不会自动重建或删除旧文件。
