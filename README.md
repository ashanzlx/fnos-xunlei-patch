<img width="449" height="552" alt="屏幕截图_28-11-2026_19117_192 168 2 145" src="https://github.com/user-attachments/assets/800b48dd-a059-4baf-a76a-5466c5e8f081" />


# 迅雷（飞牛 fnOS）并发上限调整工具

把迅雷 NAS 版「同时下载任务数」的硬上限 **5 → 10**（可自定义任意值）。

适用版本：`pan.xunlei.cli.fnos_community` **3.23.5**

---

## 一、先看效果与边界

| 场景 | 提升前 | 提升后 |
|---|---|---|
| 设置页下拉框 | 只有 1–5 | **1..N**（N 默认 10） |
| 混合任务（云盘 + 磁力） | 5 个并发 | **10 个并发** |
| 纯磁力 / 直链 | 5 个 | **10 个** |
| 纯云盘取回 | 5 个 | **10 个**（实测） |

> 并发 ≠ 速度。云盘取回单路通常已能吃满带宽，10 路主要是给磁力/小文件场景准备的。
> 机械盘或 RAID 上并发过高可能让单任务变慢，按实际情况用 `count N` 调。

---

## 二、环境要求

- fnOS，已安装迅雷应用（3.23.5）
- 有 `python3`
- 用 `sudo` 执行

---

## 三、快速开始

```bash
# 1) 把 xunlei-tool.py 传到 NAS，例如 /vol1/@apptemp/xunlei/

# 2) 在「飞牛应用中心」停止迅雷

# 3) 打补丁
sudo python3 /vol1/@apptemp/xunlei/xunlei-tool.py patch

# 4) 回应用中心启动迅雷

# 5) 打开迅雷 → 设置 → 同时下载任务数
#    下拉框里现在有 1..10，直接选 10 → 确定
#    如果还是 1..5：Ctrl+Shift+R 强刷，或换隐身窗口（浏览器缓存）

# 6) 确认状态
sudo python3 /vol1/@apptemp/xunlei/xunlei-tool.py status
```

`status` 正常输出应类似：

```
=== 进程 ===
  主程序：/var/apps/xunlei/var/config/.drive/bin/xunlei-pan-cli.3.23.5.amd64
=== 补丁 ===
  /var/apps/xunlei/target/bin/xunlei-pan-cli.3.23.5.amd64
    全部已打
      ✔ 跳过启动签名校验
      ✔ 解除重载 min(n,5)
      ✔ 启动建池 5 -> 10
=== 配置 ===
  runner_count = 10
  speed_limit  = -1
```

---

## 四、命令说明

| 命令 | 作用 | 应用状态要求 |
|---|---|---|
| `xunlei-tool.py status` | 查看进程、补丁是否齐全、当前配置 | 随意 |
| `xunlei-tool.py patch --dry-run` | 预演，只打印要改哪里 | 建议停止 |
| `xunlei-tool.py patch` | 打三处补丁（自动备份） | **必须停止** |
| `xunlei-tool.py patch --restore` | 还原到原始文件 | **必须停止** |
| `xunlei-tool.py count` | 读取当前 runner_count | 必须运行 |
| `xunlei-tool.py count 8` | 设为 8 | 必须运行 |
| `xunlei-tool.py patch --max 12` | 打补丁时直接按 12 建池 | **必须停止** |

> 补丁改的是二进制，`count` 改的是设备配置。**日常只用到 `count`**，
> 只有升级 App 后才需要重新 `patch`。

---

## 四之二、想调到 12 / 15 甚至更高

可以。脚本支持任意值（上限 127），改完池子和配置要**保持一致**：

```bash
# 1) 应用中心停止迅雷
sudo python3 /vol1/@apptemp/xunlei/xunlei-tool.py patch --max 15

# 2) 应用中心启动迅雷
sudo python3 /vol1/@apptemp/xunlei/xunlei-tool.py count 15
```

要点：

- **补丁会把设置页下拉框一起换成 1..N**，所以在界面里直接选 15 就行，不必再用 `count`。
- `patch --max N` 和界面选的 N 要一致（下拉框最大就是 N）。若想脚本化写入，`count N` 效果相同。
- 已经打过补丁的文件可以再跑 `patch --max 15`，工具会自动识别当前值并改写（不会因为"已打过"而拒绝）。
- `status` 会显示当前实际值：
  ```
  签名校验 : ✔ 已绕过
  启动建池 : 15 个 worker
  重载钳制 : 15
  界面下拉 : 1..15、1..15
  ```
- **实用区间大概 10–16**：再往上，瓶颈通常在带宽、磁盘随机写、路由 NAT 会话数，以及云端派发，
  并不在本地的 worker 数量。并发越高单任务越慢是常见现象。

---

## 五、验证是否真的生效

```bash
# 1) 池子上限（最直接）
sudo grep -h 'Set Expect count' /var/apps/xunlei/var/pan-xunlei-com.log | tail -3
#   期望：Set Expect count:10 old:5 type=user#download

# 2) 实际并发任务数
sudo tail -n 200 /var/apps/xunlei/var/pan-xunlei-com.log \
  | grep -o 't_id=[A-Za-z0-9_-]*' | sort -u | wc -l
```

对照实测：混合任务应到 10；纯云盘一般 6 左右（云端限制）；纯磁力到 10。

---

## 六、升级与回滚

**App 升级后**：二进制被替换，补丁失效，重跑即可

```bash
sudo python3 /vol1/@apptemp/xunlei/xunlei-tool.py patch
```

若提示「未找到（版本不符）」，说明新版本的函数位置变了，工具会**拒绝修改**（不会乱改）。
把新的 `xunlei-pan-cli.<版本>.amd64` 发来处理，重新定位三处特征即可。

**完全回滚**（还原成没改过的原版）：

```bash
sudo python3 /vol1/@apptemp/xunlei/xunlei-tool.py patch --restore
```

备份文件名 `.conc5.bak`，生成于第一次打补丁之前，内容始终是最原始的。

---

## 七、常见问题

**Q：`patch` 报 `Text file busy`**
应用还在跑。去应用中心「停止」，等进程消失再执行。工具在写入前也会检查进程，通常直接提示。

**Q：`count` 报「读不到后端端口」**
迅雷没在运行。启动应用后再执行。

**Q：`count` 报 HTTP 401 / 令牌过期**
先在浏览器打开一次迅雷网页端（会让日志里出现新的令牌），再重试。

**Q：设置页显示 10，但实际还是只跑 5 个**
- 补丁没打全，或打了没重启应用 → `status` 看三处数值是否都是 10
- 或配置被写回了小数字 → `count 10` 重新写一次

**Q：下拉框还是只有 1–5，但 `status` 显示「界面下拉 : 1..10」**
浏览器缓存了旧的前端 JS（文件名没变，浏览器会一直用缓存）。依次试：
1. `Ctrl + Shift + R` 强制刷新
2. 换**隐身窗口**打开（最快验证）
3. 清除该站点的缓存/网站数据（会退出登录，重登一次）

隐身窗口正常就说明文件没问题，只是缓存。以后每次重打 UI 补丁都要清一次缓存。

**Q：界面能选了，还需要 `count` 吗？**
不需要，两者等价——界面选值提交的就是同一个接口请求。`count` 主要剩这些用途：
- 不重启只看当前值（不带参数）
- 下拉框因缓存没刷新时先顶上
- 脚本化/批量设置

**Q：云盘任务之前只能跑 6 个，现在能 10 个了？**
这是正常的。补丁打齐后，worker 池从**启动那一刻**就是 10，不再依赖后续的配置重载，
所以云盘也能吃满 10。云端仍可能按账号/资源临时限流，数字偶尔波动属正常。

**Q：四条补丁能不能少打一条？**
不建议，每一条都管一段，缺一条就退化：

| 去掉哪条 | 后果 |
|---|---|
| 跳过签名校验 | 二进制被改动过，后端启动即 `panic`，应用根本起不来 |
| 解除 `min(n,5)` | 配置一重载（启动或云端推配置）池子被压回 5 |
| 启动建池 5→10 | 池子启动时只有 5，只能靠重载长到 10，单类型经常吃不满 |
| 改 UI 下拉框 | 界面里永远只有 1–5，只能靠 `count` 改值 |

---

## 八、注意事项

- 补丁与版本强绑定（当前 3.23.5），每次升级都要重做。
- 工具会绕过迅雷启动时的完整性校验，这意味着程序接受被修改过的自身；
  是否违反用户协议请自行判断并承担后果。
- 修改前请确认有可用的备份（工具会自动生成，也可手动 `cp` 一份）。

---

完整排查过程、证据链和技术细节见 [`docs/implementation.md`](docs/implementation.md)。
