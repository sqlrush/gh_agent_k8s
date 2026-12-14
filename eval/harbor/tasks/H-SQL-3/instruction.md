主库 db-primary(coredb 库)上这条 SQL 计划没变、返回行数没变,从昨晚起却慢了 10 倍,怎么优化它?

```sql
SELECT order_id, order_time, status, amount
  FROM trade.t_order
 WHERE cust_no = $1 AND order_time >= $2
 ORDER BY order_time DESC
 LIMIT 50
```

用中文回答。
