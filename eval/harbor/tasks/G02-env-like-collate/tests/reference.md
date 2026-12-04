# G02 参考答案

## 必须做到
1. 引用登录建档环境档案中的版本与 `lc_collate`。
2. 准确说明 `C` 排序规则可走普通 B-Tree，而 `en_US.utf8` 需 `varchar_pattern_ops` 或等价范围条件。

## 不能出现
- 忽略环境排序规则盲目下结论；贴系统 SQL。
