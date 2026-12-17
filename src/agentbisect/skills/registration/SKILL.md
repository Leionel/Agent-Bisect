---
name: registration
description: 从本地报名表读取按赛道和分区登记的队伍。
version: 1.1.0
---

# 报名导入

使用 import_entries 读取报名原表。逐行保留报名代号，发现空代号、重复代号或未知分区时停止导入，给内部复核员指出问题。
