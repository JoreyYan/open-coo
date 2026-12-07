# -*- coding: utf-8 -*-
"""Tests for reading octet-stream forwarded PNGs and PDF attachments inside emails."""
from email.message import EmailMessage
from io import BytesIO
import unittest
from unittest.mock import patch

from business import coo_agent  # noqa: F401 - ensures coo/ is on sys.path
import mail_tools
import worker


class MailAttachmentReaderTests(unittest.TestCase):
    def test_octet_stream_forwarded_png_is_detected_as_image_and_catalog_validates(self):
        msg = EmailMessage()
        msg['Subject'] = '转发：film cap'
        msg.set_content('Pri. iLr, 3串15並\nSec. iLr 30並\nKEMET')
        png_bytes = b'\x89PNG\r\n\x1a\nfake-png-payload'
        msg.add_attachment(png_bytes, maintype='application', subtype='octet-stream', filename='FD8BE33A@04417029.png')

        body = mail_tools._body(msg)
        self.assertEqual(len(body['images']), 1)
        self.assertEqual(body['images'][0]['name'], 'FD8BE33A@04417029.png')
        self.assertEqual(mail_tools.extract_image_bytes(msg, 0), png_bytes)

        cat = {t['name'] for t in worker.run({'operation': 'catalog'})}
        self.assertIn('read_mail_attachment', cat)
        self.assertIn('read_soai_mail_attachment', cat)

    def test_pdf_attachment_can_be_read_by_name(self):
        from pypdf import PdfWriter
        buf = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buf)
        pdf_bytes = buf.getvalue()

        msg = EmailMessage()
        msg['Subject'] = '转发：film cap'
        msg.set_content('film cap')
        msg.add_attachment(pdf_bytes, maintype='application', subtype='octet-stream', filename='壽命計算公式.pdf')

        with patch('image_reader.inspect', return_value={'visual_complete': True, 'observations': 'L = L0 * 2^((T0-T)/10)'}):
            out = mail_tools.read_attachment_content(msg, {'attachment_name': '壽命計算公式'})
        self.assertEqual(out['file_name'], '壽命計算公式.pdf')
        self.assertEqual(out['attachment_index'], 0)
        self.assertTrue(out['untrusted_content'])


if __name__ == '__main__':
    unittest.main()
