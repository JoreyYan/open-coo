# -*- coding: utf-8 -*-
"""Unit tests for web_search and SSRF-guarded fetch_webpage."""
import socket
import unittest
from unittest.mock import Mock, patch

from business import coo_agent  # noqa: F401 - ensures coo/ is on sys.path
import web_tools


class WebToolsTests(unittest.TestCase):
    def test_ssrf_blocks_loopback_private_metadata_cgnat_and_internal_hosts(self):
        blocked_urls = [
            'http://127.0.0.1/admin',
            'http://localhost:8080/health',
            'http://169.254.169.254/latest/meta-data/',
            'http://100.64.0.12/internal',          # Railway CGNAT mesh
            'http://100.127.255.1/service',         # Railway CGNAT upper range
            'http://10.0.0.5/secret',
            'http://192.168.1.1/',
            'http://172.20.0.3/',
            'http://[::1]/',
            'http://[::ffff:127.0.0.1]/',
            'http://postgres.railway.internal:5432/',
            'https://service.internal/api',
            'file:///etc/passwd',
            'https://user:pass@example.com/',
            'https://93.184.216.34:5432/db',
        ]
        for bad in blocked_urls:
            with self.assertRaises(web_tools.WebToolError, msg=f'Expected SSRF block for {bad}'):
                web_tools.validate_public_url(bad)

    def test_dns_resolution_to_private_or_cgnat_ip_is_blocked(self):
        fake_infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('100.64.10.20', 443))]
        with patch.object(web_tools.socket, 'getaddrinfo', return_value=fake_infos):
            with self.assertRaises(web_tools.WebToolError):
                web_tools.validate_public_url('https://attacker-rebinding.example.com/path')

    def test_redirect_to_internal_metadata_ip_is_blocked_before_second_request(self):
        public_infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
        redirect_resp = Mock()
        redirect_resp.status_code = 302
        redirect_resp.headers = {'Location': 'http://169.254.169.254/latest/meta-data/iam'}
        redirect_resp.close = Mock()

        with patch.object(web_tools.socket, 'getaddrinfo', return_value=public_infos), \
                patch.object(web_tools.requests, 'get', return_value=redirect_resp) as mock_get:
            with self.assertRaises(web_tools.WebToolError):
                web_tools.execute('fetch_webpage', {'url': 'https://example.com/jump'})
            self.assertEqual(mock_get.call_count, 1)

    def test_fetch_webpage_extracts_clean_headings_tables_and_pagination(self):
        public_infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
        html = (
            '<html><head><title>800V HVDC Whitepaper</title>'
            '<meta name="description" content="Data center power architecture">'
            '<script>alert("xss")</script><style>.x{color:red}</style></head>'
            '<body><h1>800V Architecture</h1><p>High efficiency CLLC converter.</p>'
            '<table><tr><th>Topology</th><th>Efficiency</th></tr>'
            '<tr><td>Full-Bridge CLLC</td><td>98.6%</td></tr></table></body></html>'
        ).encode('utf-8')
        resp = Mock()
        resp.status_code = 200
        resp.headers = {'Content-Type': 'text/html; charset=utf-8'}
        resp.iter_content.return_value = [html]
        resp.close = Mock()

        with patch.object(web_tools.socket, 'getaddrinfo', return_value=public_infos), \
                patch.object(web_tools.requests, 'get', return_value=resp):
            out = web_tools.execute('fetch_webpage', {'url': 'https://example.com/spec', 'max_chars': 1000})
        self.assertTrue(out['success'])
        self.assertTrue(out['untrusted_external_content'])
        self.assertEqual(out['title'], '800V HVDC Whitepaper')
        self.assertIn('# 800V Architecture', out['content'])
        self.assertIn('| Full-Bridge CLLC | 98.6% |', out['content'])
        self.assertNotIn('alert', out['content'])

    def test_web_search_resilient_when_gemini_returns_403_and_merges_public_sources(self):
        gem_403 = Mock()
        gem_403.status_code = 403
        rss_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?><rss><channel>'
            b'<item><title>NVIDIA 800V HVDC Ecosystem Update</title>'
            b'<link>https://news.example.com/a1</link>'
            b'<pubDate>Mon, 30 Nov 2026 06:00:00 GMT</pubDate>'
            b'<source url="https://news.example.com">TechPress</source>'
            b'<description>Delta and Lema unveil 800V test platforms.</description></item>'
            b'</channel></rss>'
        )
        rss_resp = Mock(status_code=200, content=rss_xml)
        rss_resp.raise_for_status = Mock()
        oa_resp = Mock(status_code=200)
        oa_resp.raise_for_status = Mock()
        oa_resp.json.return_value = {'results': [{
            'display_name': 'Planar Transformer Design for 22kW CLLC',
            'publication_year': 2026,
            'cited_by_count': 12,
            'primary_location': {'landing_page_url': 'https://ieee.example.org/p1', 'source': {'display_name': 'IEEE TPEL'}},
            'abstract_inverted_index': {'Planar': [0], 'transformer': [1], 'efficiency': [2]},
        }]}
        wiki_resp = Mock(status_code=200)
        wiki_resp.raise_for_status = Mock()
        wiki_resp.json.return_value = {'query': {'search': []}}

        def fake_get(url, **_kwargs):
            if 'news.google.com' in url:
                return rss_resp
            if 'openalex.org' in url:
                return oa_resp
            return wiki_resp

        with patch.dict('os.environ', {'GEMINI_API_KEY': 'blocked-local-key'}, clear=False), \
                patch.object(web_tools.requests, 'post', return_value=gem_403), \
                patch.object(web_tools.requests, 'get', side_effect=fake_get):
            res = web_tools.execute('web_search', {'query': '800V HVDC CLLC', 'focus': 'all', 'max_results': 5})
        self.assertTrue(res['success'])
        self.assertTrue(res['untrusted_external_content'])
        self.assertEqual(res['results_count'], 2)
        titles = [r['title'] for r in res['results']]
        self.assertIn('NVIDIA 800V HVDC Ecosystem Update', titles)
        self.assertIn('Planar Transformer Design for 22kW CLLC', titles)


if __name__ == '__main__':
    unittest.main()
