"""添加公众号时，未传 avatar 不应把字符串 "None" 落库。

回归：POST /api/v1/wx/mps 不带 avatar 字段时，add_mp 用
``f"{save_avatar_locally(avatar)}"`` 拼出字符串 "None" 写进 feeds.mp_cover，
前端渲染成 ``<img src="None">`` → 相对路径 /None → 404 坏图。
"""

import base64
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


ROOT = Path(__file__).resolve().parents[1]


def _stub_modules(session_factory):
    """只替换 add_mp 导入链里真正有副作用的依赖，其余用真实实现。"""

    class _Db:
        """core.auth 导入时会 Db(tag=...)；这里不建引擎。"""

        def __init__(self, *args, **kwargs):
            pass

    db = types.ModuleType("core.db")
    db.DB = types.SimpleNamespace(get_session=session_factory)
    db.Db = _Db

    queue = types.ModuleType("core.queue")
    queue.TaskQueue = types.SimpleNamespace(add_task=lambda *a, **k: None)

    class _Collector:
        def get_Articles(self, *args, **kwargs):
            return None

    class _WxGather:
        def Model(self):
            return _Collector()

    wx = types.ModuleType("core.wx")
    wx.search_Biz = lambda *a, **k: None
    wx.WxGather = _WxGather

    driver_wx = types.ModuleType("driver.wx")
    driver_wx.Wx = object

    jobs_article = types.ModuleType("jobs.article")
    jobs_article.UpdateArticle = lambda *a, **k: None

    driver_wxarticle = types.ModuleType("driver.wxarticle")
    driver_wxarticle.WXArticleFetcher = object

    # core.config 会 ``from core.base import *``，而 core.base 在导入时请求 GitHub
    # releases API；顶掉它，顺带固定 cfg.get 的默认值。
    config = types.ModuleType("core.config")
    config.cfg = types.SimpleNamespace(get=lambda key, default=None: default)
    config.API_BASE = "/api/v1/wx"

    return {
        "core.config": config,
        "core.db": db,
        "core.queue": queue,
        "core.wx": wx,
        "driver.wx": driver_wx,
        "jobs.article": jobs_article,
        "driver.wxarticle": driver_wxarticle,
    }


class AddMpAvatarTest(unittest.TestCase):
    def setUp(self):
        from core.models.feed import Feed

        # 只建 feeds：articles 用了 MySQL 的 MEDIUMTEXT，SQLite 渲染不了，本用例也用不到。
        # 共享缓存 + StaticPool：内存库在每个连接里是独立的，否则换个连接就 no such table。
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Feed.__table__.create(self.engine)
        self.factory = sessionmaker(bind=self.engine)

        # apis 目录没有 __init__.py；注册成包，add_mp 内部的相对导入 ``.base`` 才能解析。
        pkg = types.ModuleType("apis")
        pkg.__path__ = [str(ROOT / "apis")]
        spec = importlib.util.spec_from_file_location(
            "apis.mps_under_test", ROOT / "apis" / "mps.py"
        )
        module = importlib.util.module_from_spec(spec)

        # add_mp 新增分支里的 ``from core.wx import WxGather`` 是函数内导入，运行时会
        # 重新解析；_post 在同一个 patch 范围内发请求，才能命中这些桩。
        self.stubs = {"apis": pkg, **_stub_modules(self.factory)}
        with patch.dict(sys.modules, self.stubs):
            spec.loader.exec_module(module)

        self.module = module
        app = FastAPI()
        # 鉴权依赖是 Depends 在注册时解析的，事后改模块属性无效，用 dependency_overrides。
        app.dependency_overrides[module.get_current_user_or_ak] = lambda: {"role": "admin"}
        app.post("/api/v1/wx/mps")(module.add_mp)
        self.client = TestClient(app)

    def _post(self, **body):
        payload = {"mp_name": "测试号", "mp_id": base64.b64encode(b"1").decode()}
        payload.update(body)
        with patch.dict(sys.modules, self.stubs):
            resp = self.client.post("/api/v1/wx/mps", json=payload)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()["data"]

    def _cover(self):
        from core.models.feed import Feed

        with self.factory() as session:
            row = session.query(Feed).filter(Feed.faker_id == "MQ==").first()
            return row.mp_cover if row else "<missing>"

    def test_missing_avatar_stores_null_not_none_string(self):
        data = self._post()
        self.assertIsNone(data["mp_cover"])
        self.assertIsNone(self._cover())

    def test_null_avatar_stores_null_not_none_string(self):
        data = self._post(avatar=None)
        self.assertIsNone(data["mp_cover"])
        self.assertIsNone(self._cover())

    def test_explicit_avatar_is_kept(self):
        url = "http://wx.qlogo.cn/mmhead/example/0"
        data = self._post(avatar=url)
        self.assertEqual(data["mp_cover"], url)
        self.assertEqual(self._cover(), url)

    def test_failed_local_download_stores_null(self):
        # local_avatar 开启时 save_avatar_locally 下载失败也返回 None，同样不能落 "None"
        # add_mp 是 ``from core.res import save_avatar_locally`` 拿到的绑定，
        # patch core.res.avatar 里的同名函数不会影响它，直接替换这个绑定。
        with patch.object(self.module, "save_avatar_locally", return_value=None):
            data = self._post(avatar="http://wx.qlogo.cn/mmhead/broken/0")
        self.assertIsNone(data["mp_cover"])
        self.assertIsNone(self._cover())


if __name__ == "__main__":
    unittest.main()
