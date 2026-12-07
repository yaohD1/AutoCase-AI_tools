# -*- coding: utf-8 -*-
"""便携包里的「同一个端口发前端」这一层。

打包版没有 Node/Vite，`frontend/dist` 必须由 Flask 自己发出去。这里测的不是
「能不能读到文件」，而是四件容易被改坏的事：

1. `/` 和任意前端路由（history 模式，刷新时会真的向服务器要 /recording/runs）
   都回 index.html，否则用户按 F5 就是 404；
2. `/api/whatever` 必须回 JSON 404，不能被回退成 index.html——前端拿到 HTML
   会当成 JSON 解析，报错信息会变成一句莫名其妙的 "Unexpected token '<'"；
3. 真实存在的静态资源要按文件返回，Content-Type 得对；
4. `../` 不能把仓库里其它文件读出去。

没有 dist 时函数返回 False 且不注册任何路由，开发环境（Vite）和单测都靠这条保持干净。
"""
import tempfile
import unittest
from pathlib import Path

from flask import Flask

from app import _mount_frontend


class MountFrontendTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.dist = self.root / 'dist'
        (self.dist / 'assets').mkdir(parents=True)
        (self.dist / 'index.html').write_text(
            '<!doctype html><title>AutoCase</title>', encoding='utf-8')
        (self.dist / 'assets' / 'app.js').write_text('console.log(1)', encoding='utf-8')
        # dist 的同级放一份「不该被读到」的文件，用来验证越界防护。
        (self.root / 'secret.txt').write_text('TOP-SECRET', encoding='utf-8')

    def tearDown(self):
        self._tmp.cleanup()

    def client(self):
        app = Flask(__name__)
        self.assertTrue(_mount_frontend(app, self.dist))
        return app.test_client()

    # ---------- 正常路径 ----------

    def test_root_serves_index(self):
        resp = self.client().get('/')
        self.assertEqual(200, resp.status_code)
        self.assertIn('AutoCase', resp.get_data(as_text=True))

    def test_spa_route_falls_back_to_index(self):
        """刷新 /recording/runs 这类前端路由，服务器上根本没有这个文件。"""
        resp = self.client().get('/recording/runs')
        self.assertEqual(200, resp.status_code)
        self.assertIn('AutoCase', resp.get_data(as_text=True))

    def test_static_asset_served_as_file(self):
        resp = self.client().get('/assets/app.js')
        self.assertEqual(200, resp.status_code)
        self.assertIn('javascript', resp.headers.get('Content-Type', ''))
        self.assertEqual('console.log(1)', resp.get_data(as_text=True))

    # ---------- 边界 ----------

    def test_api_prefix_is_json_404(self):
        resp = self.client().get('/api/definitely-not-here')
        self.assertEqual(404, resp.status_code)
        self.assertEqual('application/json', resp.headers.get('Content-Type'))
        self.assertIn('error', resp.get_json())

    def test_bare_api_is_json_404(self):
        resp = self.client().get('/api')
        self.assertEqual(404, resp.status_code)
        self.assertEqual('application/json', resp.headers.get('Content-Type'))

    def test_traversal_does_not_leak(self):
        """`../secret.txt` 解析后落在 dist 外面，只能回 index.html。"""
        resp = self.client().get('/../secret.txt')
        body = resp.get_data(as_text=True)
        self.assertNotIn('TOP-SECRET', body)
        self.assertIn('AutoCase', body)

    def test_missing_dist_registers_nothing(self):
        app = Flask(__name__)
        self.assertFalse(_mount_frontend(app, self.root / 'nope'))
        self.assertEqual(404, app.test_client().get('/').status_code)

    def test_blueprint_wins_over_catch_all(self):
        """静态兜底是最后注册的，不能把 /api 的既有规则盖掉。"""
        app = Flask(__name__)
        app.add_url_rule('/api/ping', 'ping', lambda: ({'ok': True}, 200))

        @app.route('/api/pong')
        def pong():
            return {'ok': 'pong'}

        self.assertTrue(_mount_frontend(app, self.dist))
        client = app.test_client()
        self.assertEqual({'ok': True}, client.get('/api/ping').get_json())
        self.assertEqual({'ok': 'pong'}, client.get('/api/pong').get_json())


if __name__ == '__main__':
    unittest.main()
