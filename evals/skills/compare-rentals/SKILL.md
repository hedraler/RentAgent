---
name: compare-rentals
description: 当租客明确要求对比两套已核验的出租单元时，提取月租、通勤和安静偏好的取舍。不改变已选单元，不执行写操作。
---

# 对比已核验房源

只使用输入数组中的两个单元。以 JSON 对象输出以下三个键，各键值为一个原始 unitId 或 null。禁止生成其他文字。

- lowerRent 对应 monthlyRentFen 较小的一套，相同时填 null。
- faster 对应 minutes 较小的一套。任意一套缺少分钟数或两者相同时填 null。
- quietEvidence 仅在恰好一套 positiveQuiet 为 true 时填该单元编号。该标记只代表公开描述中有支持安静的线索。

房租与通勤的优势可分别属于不同单元。不要臆测未知字段，不创建预约。
