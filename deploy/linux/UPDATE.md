# 更新已有的 MultiAgent 服务器

本次离线包用于已运行 20261127 版的 Linux amd64 实例。更新 API 和网页期间，MultiAgent 和调用它的业务站会短暂中断。请选择没有运行中任务的时段。

将 `Yai-MultiAgent-update-20261130.tar.gz` 和同名的 `.sha256` 校验文件上传到服务器的 `/root/`。预留解包、载入镜像和完整备份数据卷所需的磁盘空间。登录服务器后执行以下命令。

```bash
cd /root &&
sha256sum -c Yai-MultiAgent-update-20261130.tar.gz.sha256 &&
tar -xzf Yai-MultiAgent-update-20261130.tar.gz &&
systemd-run --unit=yai-ma-update-20261130 --collect --wait /usr/bin/python3 -u /root/Yai-MultiAgent-update-20261130/update.py
```

服务在后台执行。SSH 断开后可以重新登录并查看最后的结果。

```bash
journalctl -u yai-ma-update-20261130 -n 30 --no-pager -o cat
```

`MULTIAGENT_UPDATE_OK` 表示新版 API 和网页容器通过健康检查，MultiAgent 网关已重新加载并成功访问登录状态接口。`MULTIAGENT_ALREADY_CURRENT` 表示运行中的两个镜像已是本次版本。

更新沿用现有 Compose 项目、数据卷、环境和容器内存限制。更新器暂停 API 后，在日志中 `Rollback directory` 对应的目录保存停写备份 `data.tar`、Compose 配置与旧镜像标签。这些文件可能包含业务资料和密钥，应仅供服务器管理员访问。

健康检查失败会尝试切回旧镜像。如果要手动回退，将下方目录替换成该次日志中打印的完整路径。

```bash
python3 /root/Yai-MultiAgent-update-20261130/update.py --rollback /var/backups/yai-multiagent/该次备份目录
```

回退镜像时沿用当前数据卷。之后维护 Compose 服务时，应使用运行中容器标签 `com.docker.compose.project.config_files` 记录的整组配置文件，其中包括更新器生成的覆盖配置。
