# -*- coding: utf-8 -*-
"""安全修复验证脚本（临时）"""
import sys, os, warnings, hmac, hashlib, py_compile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

passed = []

# ========== 1. 模板引擎沙箱 ==========
from core.lax.template_parser import TemplateParser

p = TemplateParser("")
# 合法表达式应放行
assert p._is_safe_expression("article.title"), "普通属性访问应通过"
assert p._is_safe_expression("len(articles) > 0"), "len 调用应通过"
assert p._is_safe_expression("=upper(feed.mp_name)"), "= 前缀函数调用应通过"
assert p._is_safe_expression("'2026' in now"), "in 比较应通过"
assert p._is_safe_expression("x = 1\ny = x + 1"), "多行赋值块应通过"
passed.append("沙箱: 合法表达式放行")

# dunder 逃逸必须拦截
assert not p._is_safe_expression("().__class__.__base__.__subclasses__()"), "子类逃逸应被拦截"
assert not p._is_safe_expression("x.__class__"), "__class__ 属性应被拦截"
assert not p._is_safe_expression("__import__('os')"), "__import__ 应被拦截"
assert not p._is_safe_expression("a = 1\nb = a.__class__.__mro__"), "多行 dunder 逃逸应被拦截"
assert not p._is_safe_expression("x.__dict__['_abc']"), "__dict__ 应被拦截"
assert not p._is_safe_expression("(lambda: 1)()"), "lambda 应被拦截"
passed.append("沙箱: dunder/lambda 逃逸全部拦截")

# 端到端：恶意模板不会执行
evil = TemplateParser("{% if x.__class__ %}PWNED{% endif %}")
out = evil.render({"x": 1})
assert "PWNED" not in out, "恶意条件模板不应生效"
passed.append("沙箱: 恶意模板渲染无效果")

# 正常模板端到端
from types import SimpleNamespace
tpl = TemplateParser("{% for a in articles %}- {{ a.title }}\n{% endfor %}")
out2 = tpl.render({"articles": [SimpleNamespace(title="T1"), SimpleNamespace(title="T2")]})
assert "T1" in out2 and "T2" in out2, "正常 for 循环模板应正常渲染"
passed.append("沙箱: 正常模板渲染功能完好")

# ========== 2. FileCrypto 真实加密 ==========
from core.file import FileCrypto

c = FileCrypto("test-pass-123")
data = "sensitive cookie data 敏感数据".encode('utf-8')
enc = c.encrypt(data)
assert enc.startswith(b"WRSF1"), "新格式应带 WRSF1 标记"
assert b"sensitive" not in enc and b"cookie" not in enc, "密文中不应含明文"
assert c.decrypt(enc) == data, "加解密往返应一致"
passed.append("FileCrypto: Fernet 真实加解密往返成功，密文无明文")

# 错误密码解密失败
c_wrong = FileCrypto("wrong-pass")
try:
    c_wrong.decrypt(enc)
    raise AssertionError("错误密码应解密失败")
except ValueError:
    pass
passed.append("FileCrypto: 错误密码正确拒绝")

# 旧格式(HMAC+明文)兼容解密
key = hashlib.sha256("test-pass-123".encode()).digest()
legacy = hmac.new(key, data, hashlib.sha256).digest() + data
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    assert c.decrypt(legacy) == data, "旧格式数据应可兼容解密"
passed.append("FileCrypto: 旧格式(HMAC+明文)兼容解密成功")

# 空密码直通
c_empty = FileCrypto("")
assert c_empty.encrypt(data) == data and c_empty.decrypt(data) == data
passed.append("FileCrypto: 空密码直通行为保持")

# ========== 3. 密码重置验证码 ==========
from core import auth as cauth

code = cauth.generate_reset_code()
assert len(code) == 6 and code.isdigit(), "验证码应为6位数字"
passed.append("重置码: 生成6位数字验证码(secrets源)")

cauth.create_password_reset_code("sec_test_user")
wrong = "000000" if code != "000000" else "111111"
for _ in range(5):
    assert not cauth.verify_reset_code("sec_test_user", wrong), "错误验证码应失败"
# 5次失败后验证码作废，即使正确码也失败
assert not cauth.verify_reset_code("sec_test_user", code), "超过失败上限后正确码也应作废"
passed.append("重置码: 连续5次失败后验证码作废(防暴力破解)")

cauth.create_password_reset_code("sec_test_user")
code2 = cauth._password_reset_codes["sec_test_user"][0]
assert cauth.verify_reset_code("sec_test_user", code2), "正确验证码应通过"
assert "sec_test_user" not in cauth._password_reset_codes, "验证成功后应删除"
passed.append("重置码: 正确码验证通过并即毁")

# ========== 4. 所有改动文件语法编译 ==========
files = [
    "core/lax/template_parser.py", "core/auth.py", "core/file.py",
    "core/config.py", "apis/auth.py", "apis/tools.py", "web.py",
    "tools/redis_server.py", "init_sys.py",
]
for f in files:
    py_compile.compile(os.path.join(ROOT, f), doraise=True)
passed.append("语法: 全部9个改动文件编译通过")

print("\n=== 全部验证通过 ===")
for i, msg in enumerate(passed, 1):
    print(f"  {i}. {msg}")