"""Freeze synthetic fixtures and transparent, programmatic relevance judgments.

Only the public unit documents and the query text go into the rankers.
"""

from __future__ import annotations

import json
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parent
DISTRICTS = ("滨江区", "西湖区", "拱墅区")

# Each observation is a separate simulated fact. Labels are derived from these facts
# rather than by running a retrieval engine and treating its top hits as ground truth.
FACTS = {
    "court": ("卧室向内院", "睡房朝向小区花园"),
    "glass": ("双层窗", "隔音玻璃窗"),
    "daylight": ("采光充足", "白天日照时间长"),
    "balcony": ("独立阳台", "带晾晒阳台"),
    "study": ("卧室配书桌", "留有在家办公的桌椅"),
    "fiber": ("光纤入户", "有线宽带已接通"),
    "elevator": ("电梯直达", "楼内有电梯"),
    "ramp": ("门口有无障碍坡道", "入口设有轮椅坡道"),
    "metro": ("步行五分钟到地铁站", "附近有地铁口"),
    "bus": ("楼下是公交站", "小区门口有公交站台"),
    "washer": ("配洗衣机", "室内有滚筒洗衣机"),
    "dryer": ("独立烘干机", "配有干衣机"),
    "gas": ("可用燃气灶", "厨房通天然气"),
    "kitchen": ("封闭式厨房", "厨房有独立移门"),
    "park": ("旁边是公园", "步行可到城市绿地"),
    "river": ("靠近江边步道", "河畔有跑道"),
    "storage": ("独立储物间", "有杂物储藏室"),
    "closet": ("整墙衣柜", "配大衣橱"),
    "market": ("楼下有菜场", "隔壁是生鲜市场"),
    "store": ("附近有便利店", "门口有小超市"),
    "parking": ("地下停车场", "小区有机动车位"),
    "charger": ("有汽车充电桩", "地库支持电动汽车充电"),
    "ac": ("装有空调", "配冷暖空调"),
    "heat": ("地暖已装", "铺有地板采暖系统"),
    "gate": ("小区门禁", "入口刷卡通行"),
    "guard": ("夜间有门卫值班", "晚上有保安值守"),
    "fridge": ("有大冰箱", "配冷藏冷冻冰箱"),
    "furnished": ("床和沙发齐全", "配床架、床垫和沙发"),
    "bike": ("有自行车棚", "单车可停在有顶车棚"),
    "gym": ("小区健身房", "楼内有健身中心"),
}


def corpus():
    rng = Random(20261215)
    for index in range(144):
        uid = f"E{index + 1:03}"
        room = index % 3 != 0
        pid = index // 3 * 2 + int(room)
        facts = sorted(rng.sample(sorted(FACTS), 6))
        detail = [rng.choice(FACTS[tag]) for tag in facts]
        street = "court" not in facts and rng.random() < 0.4
        detail.append("卧室临街" if street else "卧室不临街")
        layout = (
            ("东卧" if index % 3 == 1 else "西卧") if room else rng.choice(["一室一厅", "两室一厅"])
        )
        yield {
            "unitId": uid,
            "propertyId": f"P{pid:03}",
            "name": f"云溪{pid:03}苑",
            "city": "杭州市",
            "district": DISTRICTS[index // 48],
            "rentalMode": "ROOM" if room else "WHOLE",
            "revision": 1,
            "availability": "RENTED" if index % 13 == 0 else "AVAILABLE",
            "monthlyRentFen": rng.randrange(15, 30) * 10000
            if room
            else rng.randrange(26, 46) * 10000,
            "petPolicy": rng.choice(["CAT_ALLOWED", "NO_PETS", "UNKNOWN"]),
            "bath": not room or rng.choice([True, False]),
            "facing": rng.choice(["南", "东", "西", "北"]),
            "layout": layout,
            "publicDescription": "，".join(detail) + "。",
            "sourceRef": f"eval-{uid}-v1",
            "street": street,
            "facts": facts,
        }


def exclusion(unit, hard):
    if unit["availability"] != "AVAILABLE":
        return "不可租"
    if unit["city"] != hard["city"]:
        return "城市"
    if "district" in hard and unit["district"] != hard["district"]:
        return "区县"
    if "rentalMode" in hard and unit["rentalMode"] != hard["rentalMode"]:
        return "租赁方式"
    if "maxFen" in hard and unit["monthlyRentFen"] > hard["maxFen"]:
        return "超预算"
    if "cat" in hard and unit["petPolicy"] != "CAT_ALLOWED":
        return "养猫未知" if unit["petPolicy"] == "UNKNOWN" else "禁养宠物"
    if hard.get("bath") and not unit["bath"]:
        return "非独卫"
    if hard.get("notStreet") and unit["street"]:
        return "临街"
    if hard.get("notWest") and unit["facing"] == "西":
        return "西向"
    return None


# Paired paraphrases never cross the split boundary. Preferences guide judgments only.
GROUPS = [
    (
        "语义偏好",
        {},
        "court glass",
        "喜欢安静，卧室朝内院、双层窗就好",
        "睡眠浅，最好面向小区花园且窗户隔音",
    ),
    (
        "同义表达",
        {"rentalMode": "ROOM"},
        "study fiber",
        "合租，最好配书桌和光纤",
        "找个分间，平时居家办公，要是有桌椅和宽带更好",
    ),
    (
        "明确条件",
        {"district": "西湖区"},
        "metro bus",
        "西湖区，地铁站和公交站都近的优先",
        "在西湖找房，倾向旁边有地铁口和公交站台的",
    ),
    (
        "否定条件",
        {"notWest": True},
        "daylight balcony",
        "拒绝西向，喜欢采光好有阳台",
        "不要朝西的，偏好日照充足，能在阳台晒衣服",
    ),
    (
        "多条件组合",
        {"bath": True, "maxFen": 300000},
        "washer dryer",
        "三千以内独卫，最好有洗衣机和烘干机",
        "预算3000要独卫，想要能洗能烘的设备",
    ),
    (
        "明确条件",
        {"rentalMode": "WHOLE"},
        "gas kitchen",
        "整租优先有燃气灶和封闭厨房",
        "整套租，想做饭，厨房有门能用天然气就好",
    ),
    (
        "语义偏好",
        {"district": "滨江区"},
        "park river",
        "滨江区，想挨着公园和江边步道住",
        "滨江找房，喜欢绿地和河畔跑道",
    ),
    (
        "同义表达",
        {"cat": True},
        "storage closet",
        "必须能养猫，想要储物间和衣柜",
        "得允许带猫，最好杂物有地方放、衣橱够大",
    ),
    (
        "多条件组合",
        {"district": "拱墅区", "rentalMode": "ROOM"},
        "market store",
        "拱墅区分间，倾向有菜场和便利店",
        "合租只考虑拱墅，买菜最好有市场，附近有超市",
    ),
    (
        "无结果",
        {"maxFen": 100000},
        "",
        "预算1000以内，有房吗",
        "杭州找房，月租上限一千",
    ),
    (
        "语义偏好",
        {},
        "elevator ramp",
        "喜欢电梯和无障碍坡道",
        "希望坐轮椅好进楼，楼道有斜坡还能搭电梯",
    ),
    (
        "明确条件",
        {"rentalMode": "WHOLE"},
        "parking charger",
        "整租，最好带车位和充电桩",
        "想租一整套，方便停车给新能源车充电的优先",
    ),
    (
        "同义表达",
        {"district": "滨江区"},
        "ac heat",
        "滨江区，偏好空调和地暖",
        "在滨江住，最好有冷暖空调、地板采暖",
    ),
    (
        "明确条件",
        {"district": "西湖区"},
        "gate guard",
        "西湖区，想要门禁和夜间门卫",
        "只看西湖，希望刷卡出入，有保安值夜",
    ),
    (
        "语义偏好",
        {"rentalMode": "ROOM"},
        "fridge furnished",
        "分间，最好有冰箱、床和沙发",
        "找合租，倾向于配好床沙发和冷藏设备的",
    ),
    (
        "否定条件",
        {"notStreet": True},
        "bike gym",
        "不能临街，偏好车棚和健身房",
        "卧室别挨着街，能停单车和锻炼身体最好",
    ),
    (
        "多条件组合",
        {"maxFen": 350000, "rentalMode": "WHOLE"},
        "court daylight",
        "整租3500以内，希望面朝内院有阳光",
        "整套预算三千五，偏好睡房向花园、白天明亮",
    ),
    (
        "否定条件",
        {"notWest": True, "district": "拱墅区"},
        "metro study",
        "只看拱墅区，不要朝西，最好近地铁有书桌",
        "拱墅，排除西向，希望能步行坐地铁、配办公桌",
    ),
    (
        "同义表达",
        {"bath": True},
        "fiber gate",
        "一定要独卫，希望有门禁和光纤",
        "卫生间必须独用，最好能刷卡进门，有线宽带到户",
    ),
    (
        "多条件组合",
        {"cat": True, "maxFen": 300000},
        "balcony park",
        "月租三千以内能养猫，喜欢阳台和附近的公园",
        "带猫入住不超3000，偏好有晾晒阳台、旁边有绿地",
    ),
    (
        "明确条件",
        {"rentalMode": "ROOM", "district": "滨江区"},
        "bus elevator",
        "滨江合租，想离公交近，最好有电梯",
        "滨江区的分间，公交站台和电梯是加分项",
    ),
    (
        "否定条件",
        {"notStreet": True, "rentalMode": "ROOM"},
        "glass heat",
        "合租不临街，偏好双层窗和地暖",
        "分间不要靠马路的，有隔音玻璃和地板采暖更好",
    ),
    (
        "语义偏好",
        {"maxFen": 400000},
        "market fridge",
        "四千内，希望买菜方便，还有冰箱",
        "不超4000，最好附近有菜场，食材能冷藏",
    ),
    (
        "同义表达",
        {"district": "拱墅区"},
        "gas store",
        "拱墅租房，喜欢天然气做饭，想挨着便利店",
        "只看拱墅区，燃气灶和小超市是加分项",
    ),
    (
        "多条件组合",
        {"bath": True, "rentalMode": "ROOM"},
        "closet washer",
        "合租独卫，衣柜和洗衣机都有的优先",
        "分间卫生间不能共用，最好有衣橱、滚筒洗衣机",
    ),
    (
        "语义偏好",
        {"district": "西湖区"},
        "river bike",
        "西湖区，想在河边跑步，有车棚停自行车",
        "西湖房源，偏好江边步道和单车棚",
    ),
    (
        "否定条件",
        {"notStreet": True, "notWest": True},
        "storage kitchen",
        "不要西向也不要临街，希望储物间和封闭式厨房",
        "排除靠街和朝西，最好有杂物间，厨房带门",
    ),
    ("无结果", {"district": "上城区"}, "", "只看上城区的房子", "杭州上城还有房源吗"),
    (
        "无结果",
        {"rentalMode": "WHOLE", "maxFen": 240000},
        "",
        "整租最多2400元",
        "两千四封顶，不合租",
    ),
    ("无结果", {"city": "宁波市"}, "", "想在宁波租房", "只考虑宁波市的房源"),
]


def queries(units):
    for n, (category, hard, prefer, *texts) in enumerate(GROUPS, 1):
        hard = {"city": "杭州市", **hard}
        excluded, grades = {}, {}
        tags = set(prefer.split())
        for unit in units:
            uid = unit["unitId"]
            if why := exclusion(unit, hard):
                excluded.setdefault(why, []).append(uid)
            else:
                grades[uid] = len(tags.intersection(unit["facts"]))
        for offset, text in enumerate(texts):
            yield {
                "id": f"Q{n * 2 + offset - 1:02}",
                "split": "dev" if n <= 10 else "final",
                "group": f"G{n:02}",
                "category": category,
                "text": text,
                "hard": hard,
                "prefer": prefer.split(),
                "eligible": list(grades),
                "grades": grades,
                "excluded": excluded,
            }


def load(name):
    return [json.loads(line) for line in (ROOT / name).read_text("utf8").splitlines()]


if __name__ == "__main__":
    units = list(corpus())
    for name, rows in [("units.jsonl", units), ("queries.jsonl", queries(units))]:
        with (ROOT / name).open("w", encoding="utf8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
