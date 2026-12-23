# 安全漏洞修复记录

> 修复日期：2026-12-23
> 范围：基于全项目安全审查发现的高/中/低危漏洞，共修复 7 类问题，涉及 9 个文件。

---

## 修复总览

| # | 严重程度 | 问题 | 涉及文件 | 状态 |
|---|---------|------|---------|------|
| 1 | 🔴 高危 | 模板引擎 eval 黑名单沙箱可绕过（已认证 RCE） | `core/lax/template_parser.py` | ✅ 已修复 |
| 2 | 🔴 高危 | 内置 Redis 默认监听 0.0.0.0 且无密码 | `config.yaml`、`tools/redis_server.py` | ✅ 已修复 |
| 3 | 🔴 高危 | 密码重置验证码可被在线暴力破解 | `core/auth.py`、`apis/auth.py` | ✅ 已修复 |
| 4 | 🟡 中危 | CORS `*` + `allow_credentials=True` 危险组合 | `web.py` | ✅ 已修复 |
| 5 | 🟡 中危 | 文件删除接口路径前缀校验缺陷 | `apis/tools.py` | ✅ 已修复 |
| 6 | 🟡 中危 | FileCrypto "加密"为假（HMAC+明文） | `core/file.py`、`core/config.py` | ✅ 已修复 |
| 7 | 🟢 低危 | 默认管理员弱密码无告警 | `init_sys.py` | ✅ 已修复 |

---

## 1. 模板引擎 eval 沙箱绕过（RCE）

**漏洞描述**：`core/lax/template_parser.py` 使用子串黑名单（`import`、`getattr` 等）防护 eval/exec，但不含禁词的 dunder 属性链（如 `().__class__.__base__.__subclasses__()`）可遍历类层级找到 `os` 模块，执行任意系统命令。webhook 消息模板由登录用户自由创建，构成已认证 RCE。

**修复方案**：`_is_safe_expression` 升级为双层校验：
1. 保留原子串黑名单，做快速拒绝；
2. 新增 **AST 结构校验**：禁止 `import`/`ImportFrom`、`global`/`nonlocal`、`lambda`，禁止访问以下划线开头的属性（`ast.Attribute.attr`）与变量名（`ast.Name.id`），阻断全部 dunder 逃逸链。

覆盖全部 5 处 eval/exec 调用点（条件判断 `_evaluate_condition`、for 可迭代对象 `_get_iterable`、`set()`/`let()` 表达式、`_evaluate_calculation`）。

**验证**：
- `().__class__.__base__.__subclasses__()`、`x.__class__`、`__import__('os')`、多行 dunder 逃逸、lambda 均被拦截；
- 普通模板（`{% for %}`/`{{ }}`/`len()`/`=func()`）渲染功能完好；
- 项目自带单测 `core/lax/test_template_parser.py` 9/9 通过。

---

## 2. 内置 Redis 默认监听 0.0.0.0 且无密码

**漏洞描述**：`config.yaml` 与 `tools/redis_server.py` 中 Redis 默认绑定 `0.0.0.0` 且无密码，局域网内任何主机可直连读写缓存数据（含 token）。

**修复方案**：
- `config.yaml`：`redis.server.host` 默认值 `0.0.0.0` → `127.0.0.1`（`config.example.yaml` 原本已是 127.0.0.1）；
- `tools/redis_server.py`：`RedisServer.__init__`、`create_redis_server`、`run_redis_server` 及 CLI 回退默认值统一改为 `127.0.0.1`；
- 若显式配置 `0.0.0.0` 且无密码，启动时打印醒目安全警告，提示改为回环地址或设置 `REDIS_SERVER_PASSWORD`。

**部署提示**：如需外部访问 Redis，请显式设置 `REDIS_SERVER_HOST=0.0.0.0` 并**必须**同时配置 `REDIS_SERVER_PASSWORD`。

---

## 3. 密码重置验证码暴力破解

**漏洞描述**：
- 6 位数字验证码用非加密安全的 `random.choices` 生成，可被预测；
- `/password/reset` 验证接口无失败次数限制，5 分钟有效期内可无限次尝试（100 万组合可暴力命中），导致账户接管。

**修复方案**（`core/auth.py`）：
- 验证码生成改用 `secrets.choice`（密码学安全随机源）；
- 新增失败计数 `_reset_code_failures`：**连续 5 次验证失败后验证码立即作废**；
- 验证码比较改用 `secrets.compare_digest`（恒定时间，防时序攻击）；
- 签发新验证码时重置失败计数。

**修复方案**（`apis/auth.py`）：
- `/password/reset-request` 增加按客户端 IP 的限流（60 秒/次），防止恶意刷验证码与通知轰炸。

**说明**：登录接口 `/login` 已有 5 次失败锁定 30 分钟机制（`authenticate_user`），无需重复添加。

**验证**：错误码连续 5 次后，即使提供正确验证码也失败；正确码验证通过后即毁。

---

## 4. CORS 危险配置

**漏洞描述**：`web.py` 中 `allow_origins=["*"]` 与 `allow_credentials=True` 同时启用。Starlette 在带凭据模式下会反射请求 Origin，任意网站均可跨域调用 API 并读取响应（含自定义头预检），构成 CSRF/数据窃取风险。

**修复方案**：
- 默认 `*` 时自动禁用 `allow_credentials`；
- 前端如需携带 Cookie 跨域访问，通过环境变量 `CORS_ORIGINS` 配置可信 Origin 白名单（逗号分隔），此时自动启用凭据模式。

**配置示例**：
```bash
CORS_ORIGINS=https://app.example.com,https://admin.example.com
```

---

## 5. 文件删除接口路径校验缺陷

**漏洞描述**（`apis/tools.py` delete zip 接口）：
- 前缀校验 `safe_path.startswith(base_path)` 未拼接 `os.sep`，同名前缀的兄弟目录（如 `data/docs/MP123_backup/`）可通过检查；
- `request.mp_id` 本身可携带 `../` 将 `base_path` 解析到 `data/docs` 之外。

**修复方案**：
- 前缀校验改为 `safe_path.startswith(base_path + os.sep)`；
- 新增校验：`mp_id` 归一化后的 `base_path` 必须仍位于 `./data/docs` 内，否则返回 403。

---

## 6. FileCrypto 假加密

**漏洞描述**：`core/file.py` 的 `encrypt()` 只在明文前追加 32 字节 HMAC，数据实际以**明文存储**，任何拿到文件的人可直接读取（影响微信 cookie 文件 `data/key.lic`、config 加密存储等）。

**修复方案**：
- 改用 `cryptography`（已在 requirements 中）的 **Fernet**（AES-128-CBC + HMAC-SHA256，含完整性校验）真实加密；
- 密钥由密码经 **PBKDF2-SHA256**（200,000 次迭代）派生；
- 新格式带 `WRSF1` 前缀标记；
- **向后兼容**：`decrypt` 仍可读取旧格式（HMAC+明文）数据并发出弃用告警，重新保存后自动升级为真实加密格式；
- `core/config.py` 的 `_encrypt`/`_decrypt` 配套改为 base64 文本化存储密文（Fernet 密文为二进制，无法直接 utf-8 解码）。

**注意**：加密密钥默认值 `store.csol.store.werss` 仍硬编码在开源代码中（`driver/store.py`），为不破坏存量 `key.lic` 解密未改动；自部署时建议通过配置项覆盖。

**验证**：加解密往返一致、密文不含明文、错误密码拒绝、旧格式兼容解密成功、空密码直通行为保持。

---

## 7. 默认管理员弱密码告警

**漏洞描述**：`init_sys.py` 默认创建 `admin / admin@123`（`PASSWORD` 环境变量未设置时），公网部署是首要攻击目标。

**修复方案**：使用默认密码创建管理员时打印醒目安全警告，提示登录后立即改密或通过 `PASSWORD` 环境变量设置强密码。

---

## 验证汇总

| 验证项 | 结果 |
|--------|------|
| 自写验证脚本 `.tmp_debug/security_fix_test.py`（12 项断言） | ✅ 全部通过 |
| 项目自带模板引擎单测 `cd core/lax && python -m unittest test_template_parser.py` | ✅ 9/9 通过 |
| 全部 9 个改动文件 `py_compile` 语法编译 | ✅ 通过 |
| `import web` 应用整体加载（含新 CORS 配置） | ✅ 正常 |

---

## 遗留事项（未修复，供决策）

| 问题 | 位置 | 说明 |
|------|------|------|
| SSRF 面：订阅源抓取/代理可请求任意 URL | `apis/proxy.py`、feed 抓取 | 属产品功能，建议部署层防火墙限制内网段（127.0.0.1、169.254.169.254、10.x 等），或增加内网地址黑名单配置 |
| 响应头泄露版本信息 | `web.py` `X-Version`/`X-Powered-By` | 可移除或混淆；`/api/docs`（Swagger）无鉴权公开，公网部署建议关闭或加认证 |
| AK/SK 的 SK 用单轮 SHA256 存储 | `core/auth.py` | SK 为 32 位随机熵，风险可接受；如需升级 bcrypt 需迁移存量数据 |
| `os.system` f-string 拼接 | `fix_db_now.py:50,104` | 本地维护脚本、路径为常量，实际风险低 |
| Redis 启用但无密码 | 部署配置 | 代码默认已改为 127.0.0.1；如需对外服务务必设置 `REDIS_SERVER_PASSWORD` |