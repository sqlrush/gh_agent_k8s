**窗口排名**

快照 {{re:--begin (\d+) --end \d+}} 到 {{re:--begin \d+ --end (\d+)}} 之间，耗时和 CPU 排第一的都是按店铺汇总 `app.order_events` 的查询，语句标识为 `{{re:\| ([\d.]+) \| [^\n]*select shop_id}}`。它执行 {{re:\| (?:[\d.]+ \| )([\d.]+) \| [^\n]*select shop_id}} 次，累计耗时 {{re:\| (?:[\d.]+ \| )(?:[\d.]+ \| )([\d.]+) \| [^\n]*select shop_id}} 秒、CPU {{re:\| (?:[\d.]+ \| )(?:[\d.]+ \| )(?:[\d.]+ \| )([\d.]+) \| [^\n]*select shop_id}} 秒，CPU 时间相当于耗时的 {{re:CPU 时间/耗时 ([\d.]+)%}}%。CPU 可以跨线程累加，高于同段经过时间。仅凭这两项累计值无法确定是否实际使用并行或具体算子用时。

订单自连接排在其后。语句 `{{re:\| ([\d.]+) \| [^\n]*select a\.customer_id}}` 对 `app.orders` 的订单按用户编号分组，执行 {{re:\| (?:[\d.]+ \| )([\d.]+) \| [^\n]*select a\.customer_id}} 次，累计耗时 {{re:\| (?:[\d.]+ \| )(?:[\d.]+ \| )([\d.]+) \| [^\n]*select a\.customer_id}} 秒、CPU {{re:\| (?:[\d.]+ \| )(?:[\d.]+ \| )(?:[\d.]+ \| )([\d.]+) \| [^\n]*select a\.customer_id}} 秒。
