import base64
import hashlib
import hmac
import os
import warnings

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# 新加密格式标记（旧格式为 "HMAC(32字节)+明文"，无标记前缀）
_NEW_FORMAT_PREFIX = b"WRSF1"
_LEGACY_MAC_LEN = 32
_PBKDF2_ITERATIONS = 200_000


class FileCrypto:
    """
    对称加解密类

    安全加固说明：
    旧版本仅在明文后追加 HMAC 摘要（HMAC+明文），数据实际上以明文存储，
    并未被加密。现改为 Fernet（AES-128-CBC + HMAC-SHA256，含完整性校验）
    真实加密，密钥由密码经 PBKDF2-SHA256 派生。

    为向后兼容，decrypt 仍能读取旧格式（HMAC+明文）数据，但会发出弃用告警，
    建议重新保存数据以升级到真实加密格式。
    """

    def __init__(self, password: str):
        """
        初始化加解密器
        :param password: 加密密码，如果为空则跳过加解密
        """
        # 保留旧属性语义（旧格式 HMAC 校验及兼容解密仍需要）
        self.key = hashlib.sha256(password.encode()).digest() if password is not None else None
        self._fernet = None
        if password:
            # 派生密钥：PBKDF2-SHA256，盐与密码绑定，避免额外存储
            salt = hashlib.sha256(b"wepss-file-crypto-salt:" + password.encode()).digest()[:16]
            kdf = PBKDF2HMAC(
                algorithm=hashes.SHA256(),
                length=32,
                salt=salt,
                iterations=_PBKDF2_ITERATIONS,
            )
            fernet_key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
            self._fernet = Fernet(fernet_key)

    def encrypt(self, data: bytes) -> bytes:
        """
        加密数据并返回密文（如果密钥为空则直接返回原始数据）
        """
        if self._fernet is None:
            return data
        return _NEW_FORMAT_PREFIX + self._fernet.encrypt(data)

    def decrypt(self, encrypted_data: bytes) -> bytes:
        """
        解密数据并返回明文（如果密钥为空则直接返回原始数据）
        兼容两种格式：
        1. 新格式：WRSF1 前缀 + Fernet 密文
        2. 旧格式（已弃用）：HMAC(32字节) + 明文
        """
        if self._fernet is None:
            return encrypted_data
        if isinstance(encrypted_data, str):
            encrypted_data = encrypted_data.encode('utf-8')

        if encrypted_data.startswith(_NEW_FORMAT_PREFIX):
            try:
                return self._fernet.decrypt(encrypted_data[len(_NEW_FORMAT_PREFIX):])
            except InvalidToken:
                raise ValueError("解密失败：密文无效或密码错误")

        # 旧格式兼容路径：仅做 HMAC 完整性校验后返回明文
        if len(encrypted_data) < _LEGACY_MAC_LEN:
            raise ValueError("Invalid encrypted data")

        mac = encrypted_data[:_LEGACY_MAC_LEN]
        data = encrypted_data[_LEGACY_MAC_LEN:]

        h = hmac.new(self.key, data, hashlib.sha256)
        if not hmac.compare_digest(mac, h.digest()):
            raise ValueError("MAC verification failed")

        warnings.warn(
            "检测到旧格式(HMAC+明文)数据，数据并未真正加密；"
            "请重新保存数据以升级为真实加密格式",
            UserWarning,
        )
        return data

    def encrypt_to_file(self, file_path: str, data: bytes):
        """
        加密数据并存储到文件
        :param file_path: 文件路径
        :param data: 要加密的原始数据（如果密钥为空则直接存储原始数据）
        """
        encrypted_data = self.encrypt(data)
        with open(file_path, 'wb') as f:
            f.write(encrypted_data)

    def decrypt_from_file(self, file_path: str) -> bytes:
        """
        从文件读取并解密数据
        :param file_path: 文件路径
        :return: 解密后的明文数据（如果密钥为空则直接返回文件内容）
        """
        with open(file_path, 'rb') as f:
            data = f.read()

        return self.decrypt(data)


if __name__ == '__main__':
    # 使用示例
    password = "my_secret_password"  # 设置加密密码
    crypto = FileCrypto(password)  # 初始化加解密器

    # 加密解密字符串示例
    original_text = "这是一段需要加密的敏感数据"
    print(f"原文: {original_text}")

    # 加密
    encrypted_data = crypto.encrypt(original_text.encode('utf-8'))
    print(f"加密后: {base64.b64encode(encrypted_data).decode('utf-8')}")

    # 解密
    decrypted_data = crypto.decrypt(encrypted_data).decode('utf-8')
    print(f"解密后: {decrypted_data}")

    # 文件加密解密示例
    file_path = "encrypted_data.bin"
    print(f"测试文件: {file_path}")
    crypto.encrypt_to_file(file_path, original_text.encode('utf-8'))
    print("文件加密存储成功")
    restored = crypto.decrypt_from_file(file_path).decode('utf-8')
    print(f"文件解密结果: {restored}")
    os.remove(file_path)