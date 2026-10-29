# Milvus 可视化查看手册

这份文档是给以后自己打开 Milvus 可视化界面用的，目标不是解释很多底层原理，而是让你在想看知识库向量数据、collection、schema、索引状态或者 Milvus 是否正常运行的时候，可以照着步骤一步一步把页面打开，并且知道每条命令大概是在做什么。

## 整体关系

这个项目里的知识库向量数据放在 Milvus 里，而 Milvus 是一个运行在 Docker 里的向量数据库服务；Attu 是 Milvus 的网页可视化工具，也运行在 Docker 里，它不会替代 Milvus，只是帮你用浏览器看 Milvus 里面有什么，所以每次想打开可视化页面时，需要先保证 Docker Desktop 已经启动，再保证 Milvus 已经运行，最后再启动 Attu 并访问 `http://localhost:8080`。

可以把它理解成：Docker Desktop 是开机器的电源，Milvus 是真正存向量数据的仓库，etcd 是 Milvus 用来记录集合、索引和节点状态的账本，minio 是 Milvus 用来保存对象文件的仓库，而 Attu 是一个连到 Milvus 上的网页管理台。

## 第一次打开前先确认 Docker Desktop 已经启动

在 macOS 上需要先手动打开 Docker Desktop，并且等它真正启动完成之后再继续执行命令，因为后面的 Milvus、etcd、minio 和 Attu 都是 Docker 容器，如果 Docker Desktop 没启动，终端里会出现 `Cannot connect to the Docker daemon` 之类的报错，这不是项目坏了，也不是 Milvus 坏了，只是 Docker 这个运行环境还没有开起来。

如果想用终端打开 Docker Desktop，可以执行：

```bash
open -a Docker
```

然后等待几十秒，再继续下面的步骤。

## 进入项目目录

打开终端后，先进入项目目录：

```bash
cd /Users/leila/Documents/coding/tongtong
```

这条命令的意思是告诉终端，接下来所有命令都要在这个项目文件夹里执行，因为项目的 `docker-compose.yml` 文件就在这里，Docker Compose 会根据这个文件知道应该启动 `etcd`、`minio`、`milvus` 这些服务。

## 启动 Milvus 依赖服务

先启动 `etd` 和 `minio`：

```bash
docker compose up -d etcd minio
```

这里的 `docker compose up` 表示按照项目里的 `docker-compose.yml` 启动服务，`-d` 表示让服务在后台运行，不要一直占着当前终端窗口，`etcd minio` 表示这次只启动这两个服务；它们是 Milvus 的依赖服务，Milvus 需要通过 etcd 保存元信息，也需要通过 minio 保存对象文件，所以一般先让它们跑起来。

这个项目里有一个小情况需要记住：MinIO 有时候会被 Docker 的健康检查标记成 `unhealthy`，但是它的日志里如果已经显示 `Status: 1 Online, 0 Offline`，并且 `http://localhost:9000` 能访问，就说明 MinIO 服务本身其实已经起来了，只是健康检查误判了。

## 启动 Milvus

接着启动 Milvus：

```bash
docker compose up -d --no-deps milvus
```

这条命令的意思是启动 Milvus 本体，并且放到后台运行，其中 `--no-deps` 的作用是让 Docker Compose 不再因为 MinIO 被标成 `unhealthy` 而阻止 Milvus 启动，因为我们已经确认过 MinIO 实际上是可用的，所以这里绕过的是健康检查误判，而不是跳过真正必须的服务。

Milvus 启动后需要一点时间初始化，因此刚启动时可能会看到 `health: starting`，这表示它正在启动过程中，通常等 30 到 60 秒再检查会更准确。

## 检查 Milvus 状态

执行下面的命令查看当前项目相关容器的状态：

```bash
docker compose ps
```

你主要需要看 `ruirui-milvus` 这一行，只要它显示类似下面这样，就说明 Milvus 已经可以用了：

```text
ruirui-milvus   Up ... (healthy)   0.0.0.0:19530->19530/tcp
```

这里的 `Up` 表示容器正在运行，`healthy` 表示 Milvus 自己已经通过健康检查，`19530` 是 Milvus 对外提供连接的端口，Attu 以及项目后端连接 Milvus 时都会用到这个端口。

如果 `ruirui-milvus-minio` 仍然显示 `unhealthy`，但 `ruirui-milvus` 已经显示 `healthy`，那么先不用纠结 MinIO 那一行，因为我们当前的目标是打开 Milvus 可视化界面，而 Milvus 已经健康运行就足够继续下一步。

## 启动 Attu 可视化界面

如果之前已经创建过 Attu 容器，只需要执行：

```bash
docker start ruirui-attu
```

这条命令的意思是启动一个已经存在的、名字叫 `ruirui-attu` 的 Attu 容器，Attu 启动后会把网页服务暴露到你电脑的 `8080` 端口，所以浏览器访问 `http://localhost:8080` 就能看到 Milvus 的可视化管理界面。

如果执行 `docker start ruirui-attu` 的时候提示找不到容器，说明这台电脑上还没有创建过这个 Attu 容器，那么第一次需要用下面这条命令创建并启动它：

```bash
docker run -d --name ruirui-attu -p 8080:3000 \
  -e MILVUS_URL=host.docker.internal:19530 \
  zilliz/attu:v2.4
```

这条命令比较长，但每一段都只是告诉 Docker 如何创建 Attu：`docker run` 表示创建并运行一个新容器，`-d` 表示后台运行，`--name ruirui-attu` 表示给容器起名叫 `ruirui-attu`，`-p 8080:3000` 表示把电脑本机的 `8080` 端口连接到 Attu 容器内部的 `3000` 端口，`-e MILVUS_URL=host.docker.internal:19530` 表示告诉 Attu 它应该连接你电脑上的 Milvus 服务，而 `zilliz/attu:v2.4` 是 Attu 的 Docker 镜像名称。

这里的 `host.docker.internal` 是 Docker 在 macOS 上提供的特殊地址，它的意思是从容器里面访问宿主机，也就是访问你这台电脑本机；因为 Milvus 通过 `19530` 端口映射到了宿主机，所以 Attu 容器可以通过 `host.docker.internal:19530` 连到 Milvus。

## 打开网页

Attu 启动后，在浏览器里打开：

```text
http://localhost:8080
```

如果页面要求填写 Milvus 连接地址，优先填写：

```text
host.docker.internal:19530
```

如果页面要求必须带协议，就填写：

```text
http://host.docker.internal:19530
```

如果页面要求账号密码，可以先尝试留空；如果留空不行，再尝试使用 Milvus 默认账号：

```text
root
Milvus
```

进入页面后，可以在 `Collections` 里查看项目的 collection，通常这个项目使用的 collection 名字是 `enterprise_knowledge`，如果你能看到它，就说明 Attu 已经成功连上 Milvus，并且可以开始查看 schema、索引、字段和数据情况。

## 日常打开时最常用的一组命令

以后如果只是想快速打开可视化界面，可以先打开 Docker Desktop，然后在终端里直接执行下面这一组命令：

```bash
cd /Users/leila/Documents/coding/tongtong

docker compose up -d etcd minio
docker compose up -d --no-deps milvus

docker start ruirui-attu

docker compose ps
```

执行完之后打开：

```text
http://localhost:8080
```

如果 `docker start ruirui-attu` 提示 `No such container: ruirui-attu`，说明 Attu 容器还没创建过，只需要执行一次前面那条 `docker run -d --name ruirui-attu ...` 命令，之后日常使用就可以继续用 `docker start ruirui-attu`。

## 手动停止

如果只是想关掉可视化网页，而 Milvus 还想继续留着运行，可以执行：

```bash
docker stop ruirui-attu
```

这条命令只会停掉 Attu，停掉后 `http://localhost:8080` 就打不开了，但 Milvus 仍然会继续运行，项目后端仍然可以连接 Milvus。

如果今天已经不用 Milvus 和可视化界面了，可以全部停掉：

```bash
docker stop ruirui-attu
docker compose stop milvus etcd minio
```

这里的 `docker compose stop milvus etcd minio` 只是停止这几个容器，不会删除容器，也不会删除 Milvus 数据；可以把它理解成关机，而不是格式化硬盘，所以以后重新启动时仍然可以继续使用之前的数据。

## 检查是否已经停掉

如果想确认容器是不是已经停止，可以执行：

```bash
docker ps
```

`docker ps` 只显示正在运行的容器，如果里面看不到 `ruirui-attu`、`ruirui-milvus`、`ruirui-milvus-etcd` 和 `ruirui-milvus-minio`，就说明这些服务当前没有运行。

## 不建议随便删除容器

日常使用时建议优先使用 `docker stop` 和 `docker start`，不要随便使用 `docker rm`，因为 `stop` 只是停止容器，之后可以再启动，而 `rm` 是删除容器，虽然不一定删除数据卷，但会让后续启动步骤变复杂，容易出现“明明以前能用，现在容器名字找不到”的情况。

