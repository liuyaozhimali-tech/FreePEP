"""
单元测试集合 (tests/test_all.py)
涵盖：
1. 纯函数与排序、映射规则测试 (表驱动)
2. 学段匹配逻辑与空值安全性测试 (is_match_xd, nj None-safety)
3. 本地教材目录检索与结构化分类测试 (PepCatalog filter & structure)
4. AES-128-CBC 加解密链路 round-trip 与正则匹配测试
5. PepDownloader skip_if_exists 离线快路径测试
6. WebUI FastAPI API 接口测试
"""

import os
import sys
import json
import base64
import binascii
import tempfile
import threading
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from fastapi.testclient import TestClient

# 将项目根目录加入 sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from pep_core import (
    normalize_xd,
    sort_xd_key,
    sort_xk_key,
    sort_nj_key,
    map_book_xd,
    PepCatalog,
    PepDownloader,
    XD_ORDER,
    XK_ORDER_PREFIX,
    NJ_ORDER,
)
from download_all import sanitize_filename, is_match_xd
from webui import app


# ==========================================
# 1. 纯函数测试
# ==========================================

@pytest.mark.parametrize("raw, expected", [
    ("小学", "小学（六三学制）"),
    ("初中", "初中（六三学制）"),
    ("小学（五·四学制）", "小学（五四学制）"),
    ("小学（五四学制）", "小学（五四学制）"),
    ("初中（五·四学制）", "初中（五·四学制）"),
    ("初中（五四学制）", "初中（五·四学制）"),
    ("高中", "高中"),
    ("", "其他"),
    (None, "其他"),
])
def test_normalize_xd(raw, expected):
    assert normalize_xd(raw) == expected


def test_sort_keys():
    # 学段排序测试
    sorted_xds = sorted(XD_ORDER, key=sort_xd_key)
    assert sorted_xds == XD_ORDER
    # 未知学段排在后面
    assert sort_xd_key("未知学段")[0] == 1

    # 学科前缀优先排序
    sorted_xks = sorted(XK_ORDER_PREFIX, key=sort_xk_key)
    assert sorted_xks == XK_ORDER_PREFIX
    assert sort_xk_key("未知学科")[0] == 1

    # 年级排序
    sorted_njs = sorted(NJ_ORDER, key=sort_nj_key)
    assert sorted_njs == NJ_ORDER


@pytest.mark.parametrize("meta, expected", [
    ({"xd": "小学", "xdtype": "盲文"}, "盲校（盲文版）"),
    ({"xd": "初中", "xdtype": "低视力"}, "盲校（低视力版）"),
    ({"xd": "小学", "xdtype": "聋校"}, "聋校"),
    ({"xd": "小学", "xdtype": "培智"}, "培智学校"),
    ({"xd": "初中", "xdtype": "六三"}, "初中（六三学制）"),
    ({"xd": "小学", "xdtype": "六三"}, "小学（六三学制）"),
    ({"xd": "初中", "xdtype": "五四"}, "初中（五·四学制）"),
    ({"xd": "小学", "xdtype": "五四"}, "小学（五四学制）"),
    ({"xd": "高中", "xdtype": ""}, "高中"),
])
def test_map_book_xd(meta, expected):
    assert map_book_xd(meta) == expected


def test_sanitize_filename():
    assert sanitize_filename('test/book:name*1') == "test_book_name_1"
    assert sanitize_filename('test/book:name*1?"<>|') == "test_book_name_1_____"


# ==========================================
# 2. 学段匹配与空值安全
# ==========================================

@pytest.mark.parametrize("b_xd, b_xdtype, targets, expected", [
    ("小学（六三学制）", "六三学制", ["义务教育（六三学制）"], True),
    ("初中（五·四学制）", "五四学制", ["义务教育（五四学制）"], True),
    ("高中", "普通高中", ["高中"], True),
    ("小学（六三学制）", "六三学制", ["高中"], False),
    ("小学", "六三", [], True),  # 无过滤条件全部匹配
])
def test_is_match_xd(b_xd, b_xdtype, targets, expected):
    assert is_match_xd(b_xd, b_xdtype, targets) == expected


def test_nj_null_safety():
    """测试 nj 为 None 时的安全性"""
    b = {"id": "123", "title": "测试教材", "xd": "小学", "nj": None}
    nj = (b.get("nj") or "通用").strip() or "通用"
    assert nj == "通用"


# ==========================================
# 3. 目录检索与结构化分类 (读取本地 pep_catalog.json)
# ==========================================

def test_pep_catalog_filter_and_structure():
    books = PepCatalog.fetch_and_decrypt_all()
    assert len(books) > 0, "应成功从本地缓存读取教材数据"

    # 测试条件过滤
    filtered = PepCatalog.filter_books(xd="高中", xk="数学")
    assert len(filtered) > 0
    for b in filtered:
        assert b["xd"] == "高中"
        assert b["xk"] == "数学"

    # 测试关键词搜索
    kw_filtered = PepCatalog.filter_books(keyword="语文")
    assert len(kw_filtered) > 0

    # 测试结构体解析
    structure = PepCatalog.get_structure()
    assert "高中" in structure
    assert "数学" in structure["高中"]["subjects"]


# ==========================================
# 4. AES-128-CBC 加解密链路 round-trip 测试
# ==========================================

def test_aes_round_trip():
    key = PepCatalog.KEY
    iv = PepCatalog.IV

    sample_data = {"data": [{"id": "999999", "title": "单元测试教材"}]}
    plain_bytes = json.dumps(sample_data).encode("utf-8")

    # 模拟加密与 PKCS7 padding
    padder = padding.PKCS7(128).padder()
    padded_data = padder.update(plain_bytes) + padder.finalize()

    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    encryptor = cipher.encryptor()
    cipher_bytes = encryptor.update(padded_data) + encryptor.finalize()
    hex_str = binascii.hexlify(cipher_bytes).decode("ascii").upper()

    # 模拟从前端 JS 中匹配 hex_str
    mock_js = f'var o, c = "{hex_str}";'.encode("ascii")
    import re
    m = re.search(rb'c\s*=\s*"([A-F0-9]+)"', mock_js)
    assert m is not None

    extracted_hex = m.group(1).decode("ascii")
    extracted_cipher = binascii.unhexlify(extracted_hex)

    # 执行解密
    decryptor = cipher.decryptor()
    decrypted_padded = decryptor.update(extracted_cipher) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    decrypted_plain = unpadder.update(decrypted_padded) + unpadder.finalize()

    res_json = json.loads(decrypted_plain.decode("utf-8"))
    assert res_json == sample_data


# ==========================================
# 5. 下载器 skip_if_exists 离线快路径测试
# ==========================================

def test_downloader_skip_if_exists():
    with tempfile.TemporaryDirectory() as tmp_dir:
        downloader = PepDownloader(headless=True, output_dir=tmp_dir)
        fake_pdf = os.path.join(tmp_dir, "测试教材.pdf")
        # 写入大于 50KB 的假文件模拟已存在 PDF
        with open(fake_pdf, "wb") as f:
            f.write(b"%PDF-1.4 " + b"0" * 60000)

        # 调用 download_book，由于文件已存在且 > 50KB，应直接秒退并返回路径，无需启动 Playwright 浏览器
        result_path = downloader.download_book(
            book_id="1384001301261",
            custom_title="测试教材",
            skip_if_exists=True
        )
        assert result_path == fake_pdf


# ==========================================
# 6. WebUI API 接口测试
# ==========================================

client = TestClient(app)

def test_webui_api_structure():
    response = client.get("/api/structure")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert len(data) > 0


def test_webui_api_books():
    response = client.post("/api/books", json={"xd": "高中", "xk": "数学", "nj": "全部", "keyword": ""})
    assert response.status_code == 200
    data = response.json()
    assert "books" in data
    assert data["total"] > 0


def test_webui_api_status():
    response = client.get("/api/status")
    assert response.status_code == 200
    data = response.json()
    assert "is_running" in data
    assert "queue_len" in data


# ==========================================
# 7. 已下载索引与本地 PDF 查看接口测试
# ==========================================

def _fake_pdf(path: str, size: int = 60000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4 " + b"0" * size)


def test_download_index_scan_and_lookup():
    import webui as webui_module
    with tempfile.TemporaryDirectory() as tmp_dir:
        title = "义务教育教科书 语文 一年级 上册"
        pdf_path = os.path.join(tmp_dir, "小学（六三学制）", "一年级",
                                webui_module.DownloadIndex.safe_title(title) + ".pdf")
        _fake_pdf(pdf_path)
        # 体积过小的残缺文件不应被视为已下载
        _fake_pdf(os.path.join(tmp_dir, "小学（六三学制）", "二年级", "残缺教材.pdf"), size=10)

        index = webui_module.DownloadIndex(tmp_dir)
        info = index.lookup(title)
        assert info is not None
        assert info["path"] == pdf_path
        assert info["rel_dir"] == os.path.join("小学（六三学制）", "一年级")
        # 连续空白归一化后仍能命中
        assert index.lookup("  义务教育教科书   语文 一年级 上册  ") is not None
        assert index.lookup("残缺教材") is None
        assert index.lookup("") is None
        assert index.lookup(None) is None

        # 同名文件保留最新的一份（重新下载/移动后的场景）
        newer_path = os.path.join(tmp_dir, "高中", "必修",
                                  webui_module.DownloadIndex.safe_title(title) + ".pdf")
        os.utime(pdf_path, (1, 1))  # 让旧文件明显更旧
        _fake_pdf(newer_path)
        assert webui_module.DownloadIndex(tmp_dir).lookup(title)["path"] == newer_path

        # invalidate 后能感知新出现的文件
        index = webui_module.DownloadIndex(tmp_dir)
        assert index.lookup("新增教材") is None
        _fake_pdf(os.path.join(tmp_dir, "高中", "必修", "新增教材.pdf"))
        index.invalidate()
        assert index.lookup("新增教材") is not None


def test_webui_api_books_downloaded_flag(monkeypatch):
    import webui as webui_module
    with tempfile.TemporaryDirectory() as tmp_dir:
        idx = webui_module.DownloadIndex(tmp_dir)
        monkeypatch.setattr(webui_module, "download_index", idx)

        query = {"xd": "高中", "xk": "数学", "nj": "全部", "keyword": ""}
        data = client.post("/api/books", json=query).json()
        assert data["total"] > 0
        assert all(b["downloaded"] is False for b in data["books"])

        target = data["books"][0]
        _fake_pdf(os.path.join(tmp_dir, "高中", "必修",
                               webui_module.DownloadIndex.safe_title(target["title"]) + ".pdf"))
        idx.invalidate()

        data2 = client.post("/api/books", json=query).json()
        hit = next(b for b in data2["books"] if b["id"] == target["id"])
        assert hit["downloaded"] is True
        assert hit["pdf_size"] > 50000
        assert hit["pdf_mtime"] > 0


def test_add_tasks_carries_quality_and_force_flags():
    import webui as webui_module
    manager = webui_module.TaskManager()
    manager.add_tasks([{"id": "test-id", "title": "测试教材"}], high_res=True, force=True)
    assert len(manager.queue) == 1
    assert manager.queue[0]["_high_res"] is True
    assert manager.queue[0]["_force"] is True
    # 同一本书不会重复入队
    manager.add_tasks([{"id": "test-id", "title": "测试教材"}])
    assert len(manager.queue) == 1


def test_webui_api_download_status_filter(monkeypatch):
    import webui as webui_module
    with tempfile.TemporaryDirectory() as tmp_dir:
        idx = webui_module.DownloadIndex(tmp_dir)
        monkeypatch.setattr(webui_module, "download_index", idx)

        base = {"xd": "高中", "xk": "数学", "nj": "全部", "keyword": ""}
        all_data = client.post("/api/books", json={**base, "download": "全部"}).json()
        assert all_data["total"] > 1

        target = all_data["books"][0]
        _fake_pdf(os.path.join(tmp_dir, "高中", "必修",
                               webui_module.DownloadIndex.safe_title(target["title"]) + ".pdf"))
        idx.invalidate()

        downloaded = client.post("/api/books", json={**base, "download": "已下载"}).json()
        undownloaded = client.post("/api/books", json={**base, "download": "未下载"}).json()

        assert downloaded["total"] == 1
        assert downloaded["books"][0]["id"] == target["id"]
        assert downloaded["total"] + undownloaded["total"] == all_data["total"]
        assert all(b["downloaded"] is False for b in undownloaded["books"])

        # 未传 download 字段 / 未知取值时等同于「全部」，兼容旧调用
        assert client.post("/api/books", json=base).json()["total"] == all_data["total"]
        assert client.post("/api/books", json={**base, "download": "未知"}).json()["total"] == all_data["total"]


def test_task_manager_worker_crash_and_restart():
    import webui as webui_module
    manager = webui_module.TaskManager()
    manager.current_book = {"id": "book-1", "title": "测试教材"}

    def boom():
        raise RuntimeError("模拟线程崩溃")

    manager._worker_loop = boom
    manager.run_worker()  # 同步执行，模拟下载线程崩溃

    assert manager.worker_error and "模拟线程崩溃" in manager.worker_error
    assert manager.is_running is False
    assert manager.current_book is None
    # 崩溃时正在下载的教材被放回队列，重启后可继续
    assert [b["id"] for b in manager.queue] == ["book-1"]
    assert "重新启动" in manager.status_text
    assert manager.is_worker_alive() is False

    # 重启后线程恢复运行，重复重启返回 False
    stop = threading.Event()
    manager._worker_loop = stop.wait
    assert manager.start_worker() is True
    assert manager.worker_error is None
    assert manager.is_worker_alive() is True
    assert manager.start_worker() is False

    stop.set()
    manager._worker_thread.join(2)
    assert manager.is_worker_alive() is False


def test_task_manager_skips_already_downloaded(monkeypatch):
    import webui as webui_module
    with tempfile.TemporaryDirectory() as tmp_dir:
        idx = webui_module.DownloadIndex(tmp_dir)
        monkeypatch.setattr(webui_module, "download_index", idx)
        _fake_pdf(os.path.join(tmp_dir, "高中", "必修", "已有教材.pdf"))
        idx.invalidate()

        assert webui_module.TaskManager.find_existing_pdf({"title": "已有教材"}) is not None
        # 强制重下时不做查重
        assert webui_module.TaskManager.find_existing_pdf({"title": "已有教材", "_force": True}) is None
        assert webui_module.TaskManager.find_existing_pdf({"title": "尚未下载的教材"}) is None


def test_webui_api_restart_worker(monkeypatch):
    import webui as webui_module
    manager = webui_module.TaskManager()
    stop = threading.Event()
    manager._worker_loop = stop.wait
    monkeypatch.setattr(webui_module, "task_manager", manager)

    data = client.post("/api/restart_worker").json()
    assert data["restarted"] is True
    assert manager.is_worker_alive() is True

    data2 = client.post("/api/restart_worker").json()
    assert data2["restarted"] is False

    stop.set()
    manager._worker_thread.join(2)


def test_webui_api_status_worker_fields():
    data = client.get("/api/status").json()
    assert data["worker_alive"] is True
    assert data["worker_error"] is None


def test_webui_pdf_view_endpoint(monkeypatch):
    import webui as webui_module
    book = next(b for b in PepCatalog.fetch_and_decrypt_all()
                if b.get("title") == "义务教育教科书 物理 八年级下册")
    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_path = os.path.join(tmp_dir, "小学（六三学制）", "八年级",
                                webui_module.DownloadIndex.safe_title(book["title"]) + ".pdf")
        _fake_pdf(pdf_path)
        monkeypatch.setattr(webui_module, "download_index", webui_module.DownloadIndex(tmp_dir))

        res = client.get(f"/api/pdf/{book['id']}")
        assert res.status_code == 200
        assert res.headers["content-type"] == "application/pdf"
        assert res.headers["content-disposition"].startswith("inline;")
        assert res.content.startswith(b"%PDF")

        # 未下载教材 / 不存在的 ID 都应返回 404
        assert client.get("/api/pdf/000000000000000").status_code == 404
        missing = next(b for b in PepCatalog.fetch_and_decrypt_all()
                       if b.get("title") != book["title"])["id"]
        assert client.get(f"/api/pdf/{missing}").status_code == 404
