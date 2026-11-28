# 迅雷（飞牛 fnOS 原生版）同时下载任务数 5 → 10：实施记录

> 版本：`pan.xunlei.cli.fnos_community` 3.23.5（`xunlei-pan-cli.3.23.5.amd64`，62,925,320 字节）
> 状态：已完成，实测生效
> 工具：`xunlei-tool.py`（`status` / `patch` / `count` 三个子命令）

## 一、结果

| 项目 | 之前 | 现在 |
|---|---|---|
| 设置页显示 | 最多 5（下拉框只有 1–5） | 10（接口写入，持久化，重启保留） |
| worker 池 | 5 | 10 |
| 混合任务（云盘 + 磁力） | 5 | **10 个并发** |
| 纯磁力 / 直链 | 5 | **10 个** |
| 纯云盘取回 | 5 | **10 个**（三条补丁齐全后实测） |

> 只打前两条时，云盘约 6、磁力约 5；补上"启动建池 5→10"后，池子从启动就是 10，
> 不再依赖那次只覆盖三个类型的配置重载，两类任务都能吃满。云端仍可能临时限流。

## 二、限制在哪：三层，外加一层暗桩

| 层 | 原始实现 | 处理 |
|---|---|---|
| ① 网页 UI | 下拉框数组写死 1–5 | 走 `device/config` 接口写任意整数 |
| ② worker 池 | `NewWorkers` 里 `for i := 0; i < 5; i++`；`ReloadRunningCount` 再 `min(n,5)` | 两条二进制补丁 |
| ③ 重载覆盖不全 | 配置重载只对 `user#download` / `user#nfo` / `user#app` 生效，磁力那类不参与 | 必须改②里的建池循环 |
| ④ 启动签名校验 | `oauth2client.verifySign()` 用内置 RSA 公钥做 PSS 校验，失败即 `panic` | 补丁跳过判断（否则任何改动都起不来） |

第 ④ 层是最初踩的坑：只改前端数据也会让后端**静默不启动**（panic 发生在日志系统初始化之前，日志里什么都看不到）。

## 三、补丁清单：4 处，共 5 字节 + 2×128 字节

| 文件偏移 | 原字节 | 新字节 | 作用 |
|---|---|---|---|
| `0xbc594e` | `48 85 c0` **`75 29`** | `48 85 c0` **`90 90`** | 跳过启动签名校验 |
| `0x1276eca` | `…fa 04 ba 05 00 00 00…` | `…fa 09 ba 0a 00 00 00…` | 解除重载时的 `min(n,5)` |
| `0x127641c` | `…83 f8 **05** 7c dc` | `…83 f8 **0a** 7c dc` | 启动建池 5 → 10（各类型都从启动就吃满） |
| `0x244c149` / `0x26609fc` | `v=[{value:1,…},{value:5,…}]` 等 5 项数组（每处 128 字节） | `v=[1..10].map(x=>({value:x,label:""+x,id:x-1}))` 补空格到 128 字节 | 设置页下拉框 1..N（有了第 1 条才可行） |

> 前端数组改写成 `.map(...)` 形式并**用空格补齐到原长度**，两处（ES6/ES5 两份 bundle）都要改。
> 改完用 Node `--check` 验证过整段 JS 语法，表达式求值也确认生成 1..N 的 `{value,label,id}`。

三处都是等长替换，文件大小、权限、属主不变。工具按**字节特征**定位（不写死偏移），版本不符会明确报"未找到"而不是乱改。

两份副本都要改：

- `/var/apps/xunlei/target/bin/xunlei-pan-cli.3.23.5.amd64`（程序目录）
- `/vol1/@appdata/xunlei/config/.drive/bin/xunlei-pan-cli.3.23.5.amd64`（**实际被 launcher 执行的那份**）

## 四、用法

```bash
# 看一眼现状：进程、补丁是否齐全、当前 runner_count
sudo python3 xunlei-tool.py status

# 打补丁（先停应用！运行中的可执行文件被内核锁住，会报 Text file busy）
sudo python3 xunlei-tool.py patch --dry-run
sudo python3 xunlei-tool.py patch

# 改数值（应用需运行）。界面下拉框只有 1–5，别去点
sudo python3 xunlei-tool.py count           # 读取
sudo python3 xunlei-tool.py count 10        # 设为 10
sudo python3 xunlei-tool.py count 8         # 设为 8

# 回滚到原始文件（三处一起还原）
sudo python3 xunlei-tool.py patch --restore
```

备份文件是 `.conc5.bak`，在第一次打补丁前生成，内容始终是最原始的。

## 五、验证方法

```bash
# 1) 池子上限（最直接的证据）
sudo grep -h 'Set Expect count' /var/apps/xunlei/var/pan-xunlei-com.log | tail -3
#   期望：Set Expect count:10 old:5 type=user#download / user#nfo / user#app

# 2) 实际并发任务数（最近 200 行里出现过的不同任务）
sudo tail -n 200 /var/apps/xunlei/var/pan-xunlei-com.log \
  | grep -o 't_id=[A-Za-z0-9_-]*' | sort -u | wc -l

# 3) 任务类型分布（云盘 user#download / 磁力 user#download-url）
sudo grep 'Worker.processTask start task' /var/apps/xunlei/var/pan-xunlei-com.log | tail -8
```

## 六、维护与注意事项

- **升级 App 后补丁失效**（文件名带版本号，换版本就是新文件），重跑 `patch`。
  若报"未找到（版本不符）"，说明函数偏移变了，需要重新定位三段字节特征。
- **必须先停止应用**再打补丁，否则 `Text file busy`。
- 绕过完整性校验意味着程序接受被修改过的自身，可能与迅雷用户协议冲突，请自行判断。
- 补丁与版本强绑定（当前 3.23.5）。
- **并发不等于速度**：云盘取回由云端控制路数；磁力/直链取决于资源和带宽。机械盘 / RAID 上 10 路同时写可能让单任务变慢，按实际带宽用 `count` 调整更合理。

## 七、证据链（排查过程摘要）

1. 前端下拉框写死 5 项 → 接口可以写 10，但界面保存后仍是 5。
2. 改前端数据 → 后端**完全不启动**（无日志、无进程），`--restore` 后立刻恢复。
3. 用带补丁的副本手动运行，拿到 `panic: crypto/rsa: verification error` 及调用栈：
   `init.0 → initVerifySign → verifySign`（`pkg/oauth2client/algorithms.go`）。
4. 反汇编 `verifySign`：`call crypto/rsa.VerifyPSS` → `test rax, rax` → `jne panic`，改成 `nop nop` 即通过。
5. 日志出现 `Set Expect count:5 old:10`，定位到 `(*Workers).ReloadRunningCount` 的 `min(n,5)`。
6. 解除后混合测试到 10，但纯磁力仍 5；日志显示重载只覆盖三类，另找到 `NewWorkers` 的 `for i := 0; i < 5; i++`。
7. 改掉建池循环后，纯磁力也突破 5。

## 八、文件清单

| 文件 | 用途 |
|---|---|
| `xunlei-tool.py` | 三合一：`status` 查状态、`patch` 打补丁/回滚、`count` 读写并发值 |
| `README.md` | 使用手册（面向使用者，不含排查过程） |
| `LICENSE` | MIT + 免责声明 |
| `docs/implementation.md` | 本文件：排查过程与技术细节 |

> 关于"改前端下拉框"：单独改内嵌 JS 会被第 ④ 层签名校验拦下（后端静默不启动）。
> 只有在**同时跳过签名校验**之后，UI 补丁才可行——这也是它被排在第 4 条、
> 且在补丁清单里标注"有了第 1 条才可行"的原因。
