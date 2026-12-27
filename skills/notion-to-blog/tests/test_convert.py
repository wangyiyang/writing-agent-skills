"""通过命令行验证 Notion 文章转换，不访问网络或发布文章。"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse


SKILL_DIR = Path(__file__).resolve().parents[1]
PAGE_ID = "44184fbe-f081-8160-a5dc-c17603c50861"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRfoAAAAASUVORK5CYII="
)


class ConvertCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "_posts").mkdir()
        (self.root / "_config.yml").write_text("url: https://blog.example.test\n")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        shutil.copyfile(Path(__file__).with_name("fake_curl.py"), bin_dir / "curl")
        (bin_dir / "curl").chmod(0o755)
        (bin_dir / "bundle").write_text('#!/bin/sh\ntouch "$FAKE_BUILD_MARKER"\n')
        (bin_dir / "bundle").chmod(0o755)
        self.fixture_path = self.root / "fixture.json"
        self.build_marker = self.root / "build-ran"
        self.env = dict(os.environ, BLOG_ROOT=str(self.root), NOTION_API_TOKEN="fixture-token")
        self.env.update({
            "FAKE_NOTION_FIXTURE": str(self.fixture_path),
            "FAKE_BUILD_MARKER": str(self.build_marker),
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
        })
        self.fixture = {
            "page": {
                "object": "page",
                "cover": None,
                "properties": {
                    "标题": {"type": "title", "title": [{"plain_text": "Example Article"}]},
                    "计划发布日": {"type": "date", "date": {"start": "2026-12-26"}},
                },
            },
            "markdown": {"markdown": "", "truncated": False, "unknown_block_ids": []},
            "assets": {},
        }

    def asset(self, name, label):
        url = "https://files.example.test/" + name
        content = PNG + label.encode("utf-8")
        self.fixture["assets"][url] = base64.b64encode(content).decode("ascii")
        return url, content

    def convert(self, max_file_bytes=None):
        def limit_file_size():
            import resource
            resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_bytes, max_file_bytes))

        self.fixture_path.write_text(json.dumps(self.fixture))
        return subprocess.run(
            [sys.executable, str(SKILL_DIR / "convert.py"), PAGE_ID],
            cwd=self.root, env=self.env, capture_output=True, text=True,
            preexec_fn=limit_file_size if max_file_bytes is not None else None,
        )

    def rendered_image_contents(self):
        post = self.root / "_posts/2026-12-26-example-article.md"
        urls = re.findall(r"!\[[^]]*\]\((https?://[^)]+)\)", post.read_text())
        return [(self.root / urlparse(url).path.lstrip("/")).read_bytes() for url in urls]

    def test_cover_property_is_first_followed_by_three_body_images(self):
        cover, cover_data = self.asset("cover.png", "cover")
        body = [self.asset("image-{}.png".format(i), "body-{}".format(i)) for i in range(3)]
        self.fixture["page"]["properties"]["封面图"] = {
            "type": "files", "files": [{"name": "cover.png", "type": "file", "file": {"url": cover}}]
        }
        self.fixture["markdown"]["markdown"] = "\n\n".join(
            "![正文图]({})".format(url) for url, _ in body
        )

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [cover_data] + [data for _, data in body])
        self.assertTrue(self.build_marker.exists())

    def test_page_cover_is_used_when_cover_property_is_absent(self):
        cover, cover_data = self.asset("page-cover.png", "page-cover")
        image, image_data = self.asset("body.png", "body")
        self.fixture["page"]["cover"] = {"type": "external", "external": {"url": cover}}
        self.fixture["markdown"]["markdown"] = "![正文图]({})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [cover_data, image_data])

    def test_repeated_body_image_is_preserved_in_both_positions(self):
        image, image_data = self.asset("repeated.png", "repeated")
        self.fixture["markdown"]["markdown"] = "![第一次]({0})\n\n![第二次]({0})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [image_data, image_data])

    def test_failed_image_download_preserves_existing_article_and_images(self):
        first, _ = self.asset("first.png", "first")
        failed, _ = self.asset("failed.png", "failed")
        self.fixture["failed_assets"] = [failed]
        self.fixture["markdown"]["markdown"] = "![一]({})\n\n![二]({})".format(first, failed)
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")
        image_dir = self.root / "images/posts/2026-12-26-example-article"
        image_dir.mkdir(parents=True)
        (image_dir / "existing.png").write_bytes(b"existing image")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")
        self.assertEqual([(p.name, p.read_bytes()) for p in image_dir.iterdir()],
                         [("existing.png", b"existing image")])

    def test_truncated_notion_content_does_not_overwrite_article(self):
        self.fixture["markdown"].update({"markdown": "部分正文", "truncated": True})
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")

    def test_unknown_notion_blocks_do_not_overwrite_article(self):
        self.fixture["markdown"].update({"markdown": "部分正文", "unknown_block_ids": ["missing-block"]})
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")

    def test_multiple_images_on_one_line_keep_their_order(self):
        first, first_data = self.asset("first.png", "first")
        second, second_data = self.asset("second.png", "second")
        self.fixture["markdown"]["markdown"] = "![一]({}) 和 ![二]({})".format(first, second)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [first_data, second_data])

    def test_image_url_with_parentheses_is_preserved(self):
        image, data = self.asset("chart(v1).png", "parentheses")
        self.fixture["markdown"]["markdown"] = "![图]({})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [data])

    def test_image_syntax_in_fenced_code_is_not_downloaded(self):
        image, image_data = self.asset("actual.png", "actual")
        code = "```markdown\n![示例](https://example.test/not-an-image.png)\n```"
        self.fixture["markdown"]["markdown"] = code + "\n\n![正文]({})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        post = (self.root / "_posts/2026-12-26-example-article.md").read_text()
        self.assertIn(code, post)
        self.assertEqual((self.root / "images/posts/2026-12-26-example-article/01.png").read_bytes(),
                         image_data)

    def test_image_syntax_in_inline_code_is_not_downloaded(self):
        image, image_data = self.asset("actual.png", "actual")
        code = "`![示例](https://example.test/not-an-image.png)`"
        self.fixture["markdown"]["markdown"] = code + "\n\n![正文]({})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        post = (self.root / "_posts/2026-12-26-example-article.md").read_text()
        self.assertIn(code, post)
        self.assertEqual((self.root / "images/posts/2026-12-26-example-article/01.png").read_bytes(),
                         image_data)

    def test_download_size_mismatch_preserves_existing_output(self):
        image, _ = self.asset("bad-size.png", "payload")
        self.fixture["reported_sizes"] = {image: 1}
        self.fixture["markdown"]["markdown"] = "![正文]({})".format(image)
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")
        image_dir = self.root / "images/posts/2026-12-26-example-article"
        image_dir.mkdir(parents=True)
        (image_dir / "existing.png").write_bytes(b"existing image")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")
        self.assertEqual([(p.name, p.read_bytes()) for p in image_dir.iterdir()],
                         [("existing.png", b"existing image")])

    def test_cover_extension_uses_image_data_not_url_query(self):
        cover, cover_data = self.asset("cover.png?download=other.jpg", "cover")
        self.fixture["page"]["properties"]["封面图"] = {
            "type": "files", "files": [{"name": "cover.png", "type": "file", "file": {"url": cover}}]
        }
        self.fixture["markdown"]["markdown"] = "正文"

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        image = self.root / "images/posts/2026-12-26-example-article/cover.png"
        self.assertEqual(image.read_bytes(), cover_data)

    def test_escaped_image_syntax_is_left_as_text(self):
        image, image_data = self.asset("actual.png", "actual")
        escaped = r"\![示例](https://example.test/not-an-image.png)"
        self.fixture["markdown"]["markdown"] = escaped + "\n\n![正文]({})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        post = (self.root / "_posts/2026-12-26-example-article.md").read_text()
        self.assertIn(escaped, post)
        self.assertEqual((self.root / "images/posts/2026-12-26-example-article/01.png").read_bytes(),
                         image_data)

    def test_markdown_escaped_parentheses_are_decoded_for_download(self):
        image, image_data = self.asset("chart(v1).png", "escaped-url")
        escaped_url = image.replace("(", r"\(").replace(")", r"\)")
        self.fixture["markdown"]["markdown"] = "![正文]({})".format(escaped_url)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [image_data])

    def test_cover_property_takes_priority_and_only_first_file_is_used(self):
        first, first_data = self.asset("first.png", "first-cover")
        second, _ = self.asset("second.png", "second-cover")
        fallback, _ = self.asset("fallback.png", "page-cover")
        self.fixture["page"]["properties"]["封面图"] = {
            "type": "files", "files": [
                {"name": "first.png", "type": "file", "file": {"url": first}},
                {"name": "second.png", "type": "file", "file": {"url": second}},
            ],
        }
        self.fixture["page"]["cover"] = {"type": "external", "external": {"url": fallback}}
        self.fixture["markdown"]["markdown"] = "正文"

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [first_data])

    def test_no_cover_or_body_images_keeps_article_without_images(self):
        self.fixture["markdown"]["markdown"] = "没有配图的正文。"

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rendered_image_contents(), [])
        self.assertTrue(self.build_marker.exists())

    def test_empty_image_is_rejected_without_overwriting_output(self):
        image = "https://files.example.test/empty.png"
        self.fixture["assets"][image] = ""
        self.fixture["markdown"]["markdown"] = "![正文]({})".format(image)
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")

    def test_nested_link_in_alt_text_is_preserved(self):
        image, image_data = self.asset("chart.png", "chart")
        alt = "说明 [参考链接](https://example.test/reference)"
        self.fixture["markdown"]["markdown"] = "![{}]({})".format(alt, image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        post = (self.root / "_posts/2026-12-26-example-article.md").read_text()
        self.assertIn("![{}](https://blog.example.test/images/posts/".format(alt), post)
        self.assertEqual((self.root / "images/posts/2026-12-26-example-article/01.png").read_bytes(),
                         image_data)

    def test_unhandled_image_address_stops_before_modifying_output(self):
        self.fixture["markdown"]["markdown"] = "![正文](/local/image.png)"
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")

    def test_non_image_response_does_not_replace_existing_article(self):
        image = "https://files.example.test/broken.png"
        self.fixture["assets"][image] = base64.b64encode(b"<html>error</html>").decode("ascii")
        self.fixture["markdown"]["markdown"] = "![正文]({})".format(image)
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")

    def test_suggested_git_add_targets_only_the_generated_post(self):
        self.fixture["markdown"]["markdown"] = "没有配图的正文。"

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("git add -- _posts/2026-12-26-example-article.md", result.stdout)
        self.assertNotIn("git add -A _posts/", result.stdout)

    @unittest.skipUnless(os.name == "posix", "文件大小限制需要 POSIX")
    def test_failed_article_write_preserves_existing_article_and_images(self):
        image, _ = self.asset("actual.png", "actual")
        self.fixture["markdown"]["markdown"] = "![正文]({})\n\n".format(image) + "x" * 5000
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")
        image_dir = self.root / "images/posts/2026-12-26-example-article"
        image_dir.mkdir(parents=True)
        (image_dir / "existing.png").write_bytes(b"existing image")

        result = self.convert(max_file_bytes=1024)

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")
        self.assertEqual([(p.name, p.read_bytes()) for p in image_dir.iterdir()],
                         [("existing.png", b"existing image")])

    def test_non_http_cover_is_rejected_before_writing(self):
        cover = "file:///tmp/not-a-web-image.png"
        self.fixture["assets"][cover] = base64.b64encode(PNG).decode("ascii")
        self.fixture["page"]["properties"]["封面图"] = {
            "type": "files", "files": [{"name": "cover.png", "type": "external", "external": {"url": cover}}]
        }
        post = self.root / "_posts/2026-12-26-example-article.md"
        post.write_text("existing article")

        result = self.convert()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.build_marker.exists())
        self.assertEqual(post.read_text(), "existing article")

    def test_extensionless_jpeg_cover_uses_its_real_image_format(self):
        cover = "https://files.example.test/download?id=123"
        jpeg = b"\xff\xd8\xff\xe0mock-jpeg"
        self.fixture["assets"][cover] = base64.b64encode(jpeg).decode("ascii")
        self.fixture["page"]["cover"] = {"type": "external", "external": {"url": cover}}
        self.fixture["markdown"]["markdown"] = "正文"

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        image = self.root / "images/posts/2026-12-26-example-article/cover.jpg"
        self.assertEqual(image.read_bytes(), jpeg)

    def test_image_syntax_in_blockquote_code_is_not_downloaded(self):
        image, image_data = self.asset("actual.png", "actual")
        code = "> ```markdown\n> ![示例](https://example.test/not-an-image.png)\n> ```"
        self.fixture["markdown"]["markdown"] = code + "\n\n![正文]({})".format(image)

        result = self.convert()

        self.assertEqual(result.returncode, 0, result.stderr)
        post = (self.root / "_posts/2026-12-26-example-article.md").read_text()
        self.assertIn(code, post)
        self.assertEqual((self.root / "images/posts/2026-12-26-example-article/01.png").read_bytes(),
                         image_data)


if __name__ == "__main__":
    unittest.main()
