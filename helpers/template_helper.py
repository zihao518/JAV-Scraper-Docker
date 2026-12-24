import os
import re
import sys

# Windows 保留设备名：即使加了扩展名（如 "CON.txt"）也不能作为文件/目录名
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Windows 经典 MAX_PATH 为 260；留出文件名（如 ABC-123-CD1.mp4 / extrafanart/fanart10.jpg）的余量
_WIN_MAX_DIR_LEN = 200


def clean_path_component(val: str) -> str:
    r"""
    把一个路径分量清洗成三大平台都合法的目录名：
    - 替换 \ / : * ? " < > | 与控制字符（Windows 全部非法，POSIX 至少 / 非法）
    - 去掉首尾空白与结尾的 . （Windows 会静默截掉结尾的点/空格，导致路径不一致）
    - 命中 Windows 保留设备名时加下划线前缀
    """
    val = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", str(val))
    val = val.strip().rstrip(". ")
    if val.split(".")[0].upper() in _WIN_RESERVED:
        val = "_" + val
    return val

def format_target_path(template: str, output_dir: str, code: str, detail: dict) -> str:
    """
    根据用户定义的分级命名模板，格式化出归档文件夹的目标物理绝对路径。
    模板支持变量：
      - {number}: 完整番号，例如 SSNI-001
      - {letters}: 番号前缀，例如 SSNI
      - {title}: 标题（会应用标题长度限制）
      - {actress}: 演员列表（超过 3 人时显示"多人作品"）
      - {series}: 系列名
      - {maker}: 片商/制作商
      - {label}: 发行商
      - {director}: 仅取第一位导演
      - {YYYY}: 发行年份（无日期时为 1970）
      - {YY}: 发行年份后两位数，例如 26（无日期时为 70）
      - {MM}: 发行月份（无日期时为 01）
      - {DD}: 发行日期（无日期时为 01）
      旧字段继续兼容：{actor} 第一主演、{studio} 片商、{code} 番号、
      {year} 发行年份、{date} 发行日期。支持多级路径如 {YYYY}/{MM}/{number}。
    """
    if not template:
        template = "{actor}/{[code]} {title}"
        
    # 提取演员
    actors = detail.get("actors", [])
    actor = actors[0].strip() if actors else "未知演员"
    
    # 提取片商
    studio = detail.get("series", "") or detail.get("maker", "") or detail.get("publisher", "") or detail.get("producer", "") or "未知片商"
    studio = studio.strip()
    
    # 提取标题与日期
    title = detail.get("title", "").strip()
    date = detail.get("date", "").strip()
    
    # 提取年份
    year = "未知年份"
    if date:
        match = re.search(r'\b\d{4}\b', date)
        if match:
            year = match.group(0)
            
    actor_clean = clean_path_component(actor) or "未知演员"
    studio_clean = clean_path_component(studio) or "未知片商"
    title_clean = clean_path_component(title) or "未知标题"
    code_clean = clean_path_component(code) or "未知番号"
    year_clean = clean_path_component(year) or "未知年份"
    date_clean = clean_path_component(date) or "未知日期"

    # 新字段
    letters_match = re.match(r'[A-Za-z]+', code_clean)
    letters_clean = letters_match.group(0).upper() if letters_match else code_clean
    actress_list = [a.strip() for a in actors if a and a.strip()]
    if not actress_list:
        actress_clean = "未知演员"
    elif len(actress_list) > 3:
        actress_clean = "多人作品"
    else:
        actress_clean = clean_path_component("、".join(actress_list)) or "未知演员"
    series_clean = clean_path_component(detail.get("series", "") or "") or "未知系列"
    maker_clean = clean_path_component(detail.get("maker", "") or detail.get("producer", "") or "") or "未知片商"
    label_clean = clean_path_component(detail.get("label", "") or detail.get("publisher", "") or "") or "未知发行商"
    directors = detail.get("directors") or detail.get("director") or []
    if isinstance(directors, str):
        directors = [directors]
    director_clean = clean_path_component(directors[0].strip()) if directors and str(directors[0]).strip() else "未知导演"
    date_match = re.search(r'(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})', date)
    if date_match:
        yyyy, mm, dd = date_match.group(1), date_match.group(2).zfill(2), date_match.group(3).zfill(2)
    elif year != "未知年份":
        yyyy, mm, dd = year, "01", "01"
    else:
        yyyy, mm, dd = "1970", "01", "01"

    # 执行模板变量替换 (忽略大小写，且支持花括号内的修饰符如 {[code]})
    # 长 key 在前，避免 {YYYY} 被 year 之类短 key 抢先匹配
    replacements = {
        "number": code_clean,
        "letters": letters_clean,
        "actress": actress_clean,
        "director": director_clean,
        "series": series_clean,
        "maker": maker_clean,
        "label": label_clean,
        "actor": actor_clean,
        "studio": studio_clean,
        "code": code_clean,
        "title": title_clean,
        "yyyy": yyyy,
        "year": year_clean,
        "date": date_clean,
        "yy": yyyy[-2:],
        "mm": mm,
        "dd": dd,
    }
    
    # 单趟替换全部命中的变量：逐 key 替换会在替换第一个后直接返回，
    # {code title} 这类组合占位符只换一半；单趟 alternation 也不会扫到已替换的值
    keys_pattern = re.compile('|'.join(re.escape(k) for k in replacements), re.IGNORECASE)

    def replace_placeholder(match):
        inner = match.group(1)
        if not keys_pattern.search(inner):
            return match.group(0)
        return keys_pattern.sub(lambda m: replacements[m.group(0).lower()], inner)
        
    path_rel = re.sub(r'\{([^{}]+)\}', replace_placeholder, template)
        
    # 分割相对路径，规范化并防范路径穿越 (..)
    parts = []
    # 兼容斜杠和反斜杠分割
    split_parts = re.split(r'[\\/]', path_rel)
    for p in split_parts:
        # 模板里用户手写的字面量（如 "我的收藏."）同样要过一遍清洗，
        # 否则 Windows 上会得到与预期不一致的目录名
        p_clean = clean_path_component(p)
        if not p_clean or p_clean in ('.', '..'):
            continue
        parts.append(p_clean)
        
    if not parts:
        parts = [f"[{code_clean}] {title_clean}"]
        
    # 最后一级目录进行最大安全长度截断，防止超出系统限制 (建议截断至 80 字符)
    parts[-1] = parts[-1][:80].rstrip(". ").strip()

    # 拼接并生成最终绝对路径
    target_folder = os.path.abspath(os.path.join(output_dir, *parts))

    # Windows 未开启长路径支持时整条路径不能超过 260 字符；
    # 保存路径本身很深（如 D:\影片库\整理\...）时继续压缩最后一级目录
    if sys.platform == "win32" and len(target_folder) > _WIN_MAX_DIR_LEN:
        overflow = len(target_folder) - _WIN_MAX_DIR_LEN
        keep = max(len(parts[-1]) - overflow, len(code_clean) + 2)
        parts[-1] = parts[-1][:keep].rstrip(". ").strip()
        target_folder = os.path.abspath(os.path.join(output_dir, *parts))
    return target_folder
