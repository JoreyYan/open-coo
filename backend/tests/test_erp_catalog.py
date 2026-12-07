import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from erp_catalog_api import erp_catalog_bp


def make_app():
    app = Flask(__name__)
    app.register_blueprint(erp_catalog_bp)

    @app.get('/api/erp/deploy/param')
    def get_param():
        """取某工位某产品的完整配置JSON。query: ?deployment_id=xxx&product_code=yyy"""
        return {}

    @app.post('/api/erp/deploy/param')
    def write_param():
        return {}

    @app.get('/api/erp/thing/<record_id>')
    def thing(record_id):
        return {}

    @app.get('/health')
    def health():
        return {}
    return app


class ErpCatalogTests(unittest.TestCase):
    def test_requires_the_service_key(self):
        client = make_app().test_client()
        with patch.dict('os.environ', {'COO_KEY': 'service-key'}):
            self.assertEqual(client.get('/api/erp/_catalog').status_code, 401)
            self.assertEqual(client.get('/api/erp/_catalog', headers={'X-COO-Key': 'wrong'}).status_code, 401)
        with patch.dict('os.environ', {'COO_KEY': ''}):
            self.assertEqual(client.get('/api/erp/_catalog', headers={'X-COO-Key': ''}).status_code, 401)

    def test_lists_get_routes_with_docs_and_path_args(self):
        client = make_app().test_client()
        with patch.dict('os.environ', {'COO_KEY': 'service-key'}):
            data = client.get('/api/erp/_catalog', headers={'X-COO-Key': 'service-key'}).get_json()
        routes = {r['path']: r for r in data['routes']}
        self.assertIn('query: ?deployment_id=xxx', routes['/api/erp/deploy/param']['doc'])
        self.assertEqual(routes['/api/erp/thing/<record_id>']['path_args'], ['record_id'])
        self.assertNotIn('/api/erp/_catalog', routes)
        self.assertNotIn('/health', routes)


if __name__ == '__main__':
    unittest.main()
