# Ashare MCP Server

A股股票行情数据 MCP Server，基于 [Ashare](https://github.com/mpquant/Ashare) 封装。

## 功能

- 按名称/代码搜索A股股票
- 获取单只股票K线行情（日线/周线/月线/分钟线）
- 批量获取多只股票实时价格摘要
- 获取股票实时报价
- 多股票行情对比

## 安装

```bash
cd ashare_mcp
pip install -r requirements.txt
```

## 使用

### 直接运行

```bash
python server.py
```

### 作为 MCP Server 配置

在 MiMoCode 或 Claude Desktop 的 MCP 配置中添加：

```json
{
  "mcpServers": {
    "ashare": {
      "command": "python",
      "args": ["D:/code/stock/ashare_mcp/server.py"]
    }
  }
}
```

## 提供的 Tools

| Tool | 说明 |
|------|------|
| `ashare_search` | 按名称/代码搜索A股股票 |
| `ashare_get_quote` | 获取单只股票K线行情数据 |
| `ashare_batch_quote` | 批量获取多只股票行情摘要 |
| `ashare_get_realtime` | 获取股票实时价格 |
| `ashare_compare` | 对比多只股票行情走势 |

## 证券代码格式

支持多种格式，自动识别：

- 通达信: `sh000001`, `sz399006`
- 聚宽: `600519.XSHG`, `399006.XSHE`
- 纯数字: `600519` (自动判断市场)

## K线周期

| 参数 | 说明 |
|------|------|
| `1m` | 1分钟线 |
| `5m` | 5分钟线 |
| `15m` | 15分钟线 |
| `30m` | 30分钟线 |
| `60m` | 60分钟线 |
| `1d` | 日线 (默认) |
| `1w` | 周线 |
| `1M` | 月线 |

## 数据来源

- 新浪财经 (主)
- 腾讯股票 (备)

双核心自动切换，保证数据可用性。
