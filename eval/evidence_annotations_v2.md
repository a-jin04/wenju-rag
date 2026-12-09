# HTTPX 证据标注表 v2（最小人工核对版）

- 问题数：20；可回答：19；资料外：1。
- 分组：{'cross_zh': 4, 'exact_en': 9, 'mixed_id': 2, 'near_concept': 2, 'out_of_corpus': 1, 'symptom_zh': 2}。
- 划分：{'dev': 12, 'holdout': 8}；同 `related_group` 整组分配。
- 证据片段：32 段，全部在对应文件中找到（每段出现 1 次）。

## 逐题标注

| ID | split | 分组 | 答案依据来源 | 背景来源 | 证据片段（来源:行号） |
| --- | --- | --- | --- | --- | --- |
| HX-Q01 | dev | exact_en | docs/quickstart.md<br>docs/timeouts.md | 无 | docs/quickstart.md:457-457<br>docs/timeouts.md:3-4 |
| HX-Q02 | dev | exact_en | docs/timeouts.md<br>docs/exceptions.md | 无 | docs/timeouts.md:45-46<br>docs/exceptions.md:12-16 |
| HX-Q03 | holdout | exact_en | docs/resource-limits.md | docs/timeouts.md<br>docs/clients.md | docs/resource-limits.md:4-5<br>docs/resource-limits.md:6-7<br>docs/resource-limits.md:8-8 |
| HX-Q04 | dev | exact_en | docs/transports.md | docs/exceptions.md | docs/transports.md:17-17 |
| HX-Q05 | holdout | exact_en | docs/environment_variables.md | docs/proxies.md<br>docs/transports.md | docs/environment_variables.md:41-41 |
| HX-Q06 | dev | exact_en | docs/ssl.md | docs/environment_variables.md | docs/ssl.md:23-23 |
| HX-Q07 | dev | exact_en | docs/quickstart.md | docs/exceptions.md | docs/quickstart.md:511-512<br>docs/quickstart.md:291-291 |
| HX-Q08 | dev | cross_zh | docs/quickstart.md<br>docs/timeouts.md | 无 | docs/quickstart.md:457-457<br>docs/timeouts.md:3-4 |
| HX-Q09 | holdout | cross_zh | docs/resource-limits.md | docs/timeouts.md<br>docs/clients.md | docs/resource-limits.md:4-5<br>docs/resource-limits.md:6-7<br>docs/resource-limits.md:8-8 |
| HX-Q10 | holdout | cross_zh | docs/quickstart.md | docs/async.md | docs/quickstart.md:378-378 |
| HX-Q11 | dev | cross_zh | docs/ssl.md | docs/environment_variables.md | docs/ssl.md:23-23 |
| HX-Q12 | holdout | mixed_id | docs/environment_variables.md | docs/proxies.md<br>docs/transports.md | docs/environment_variables.md:41-41 |
| HX-Q13 | dev | mixed_id | docs/transports.md | docs/exceptions.md | docs/transports.md:17-17 |
| HX-Q14 | dev | symptom_zh | docs/timeouts.md | docs/resource-limits.md | docs/timeouts.md:57-61 |
| HX-Q15 | holdout | symptom_zh | docs/troubleshooting.md | docs/proxies.md | docs/troubleshooting.md:30-30<br>docs/troubleshooting.md:32-32 |
| HX-Q16 | dev | near_concept | docs/timeouts.md | docs/exceptions.md | docs/timeouts.md:48-50<br>docs/timeouts.md:51-53 |
| HX-Q17 | holdout | near_concept | docs/exceptions.md<br>docs/quickstart.md | 无 | docs/exceptions.md:9-29<br>docs/quickstart.md:499-502<br>docs/quickstart.md:522-523 |
| HX-Q18 | dev | exact_en | docs/transports.md | 无 | docs/transports.md:307-311 |
| HX-Q19 | holdout | out_of_corpus | 无 | 无 | 无（资料外） |
| HX-Q20 | dev | exact_en | docs/quickstart.md<br>docs/timeouts.md | 无 | docs/quickstart.md:457-457<br>docs/timeouts.md:3-4 |

## 证据片段原文

### HX-Q01（dev, exact_en）

- 问题：What is the default timeout for network inactivity in HTTPX?
- 答案依据来源：docs/quickstart.md, docs/timeouts.md
- 背景来源（不用于答案命中）：无
- 片段 1：`docs/quickstart.md` 第 457—457 行

```text
The default timeout for network inactivity is five seconds.
```
- 片段 2：`docs/timeouts.md` 第 3—4 行

```text
The default behavior is to raise a `TimeoutException` after 5 seconds of
network inactivity.
```

### HX-Q02（dev, exact_en）

- 问题：What are the four types of timeouts that HTTPX may raise?
- 答案依据来源：docs/timeouts.md, docs/exceptions.md
- 背景来源（不用于答案命中）：无
- 片段 1：`docs/timeouts.md` 第 45—46 行

```text
There are four different types of timeouts that may occur. These are **connect**,
**read**, **write**, and **pool** timeouts.
```
- 片段 2：`docs/exceptions.md` 第 12—16 行

```text
            * TimeoutException
                * ConnectTimeout
                * ReadTimeout
                * WriteTimeout
                * PoolTimeout
```

### HX-Q03（holdout, exact_en）

- 问题：What are the default values of max_keepalive_connections, max_connections, and keepalive_expiry in httpx.Limits?
- 答案依据来源：docs/resource-limits.md
- 背景来源（不用于答案命中）：docs/timeouts.md, docs/clients.md
- 片段 1：`docs/resource-limits.md` 第 4—5 行

```text
- `max_keepalive_connections`, number of allowable keep-alive connections, or `None` to always
allow. (Defaults 20)
```
- 片段 2：`docs/resource-limits.md` 第 6—7 行

```text
- `max_connections`, maximum number of allowable connections, or `None` for no limits.
(Default 100)
```
- 片段 3：`docs/resource-limits.md` 第 8—8 行

```text
- `keepalive_expiry`, time limit on idle keep-alive connections in seconds, or `None` for no limits. (Default 5)
```

### HX-Q04（dev, exact_en）

- 问题：When HTTPTransport is created with retries=1, which exceptions trigger a retry?
- 答案依据来源：docs/transports.md
- 背景来源（不用于答案命中）：docs/exceptions.md
- 片段 1：`docs/transports.md` 第 17—17 行

```text
Connection retries are also available via this interface. Requests will be retried the given number of times in case an `httpx.ConnectError` or an `httpx.ConnectTimeout` occurs, allowing smoother operation under flaky networks. If you need other forms of retry behaviors, such as handling read/write errors or reacting to `503 Service Unavailable`, consider general-purpose tools such as [tenacity](https://github.com/jd/tenacity).
```

### HX-Q05（holdout, exact_en）

- 问题：What does the NO_PROXY environment variable do in HTTPX?
- 答案依据来源：docs/environment_variables.md
- 背景来源（不用于答案命中）：docs/proxies.md, docs/transports.md
- 片段 1：`docs/environment_variables.md` 第 41—41 行

```text
`NO_PROXY` disables the proxy for specific urls
```

### HX-Q06（dev, exact_en）

- 问题：Which CA bundle does HTTPX use by default for HTTPS certificate verification?
- 答案依据来源：docs/ssl.md
- 背景来源（不用于答案命中）：docs/environment_variables.md
- 片段 1：`docs/ssl.md` 第 23—23 行

```text
By default the [certifi CA bundle](https://certifiio.readthedocs.io/en/latest/) is used for SSL verification.
```

### HX-Q07（dev, exact_en）

- 问题：Which exception does response.raise_for_status() raise for a 404 response?
- 答案依据来源：docs/quickstart.md
- 背景来源（不用于答案命中）：docs/exceptions.md
- 片段 1：`docs/quickstart.md` 第 511—512 行

```text
The `HTTPStatusError` class is raised by `response.raise_for_status()` on responses which are not a 2xx success code.
These exceptions include both a `.request` and a `.response` attribute.
```
- 片段 2：`docs/quickstart.md` 第 291—291 行

```text
httpx._exceptions.HTTPStatusError: 404 Client Error: Not Found for url: https://httpbin.org/status/404
```

### HX-Q08（dev, cross_zh）

- 问题：HTTPX 默认的网络不活动超时是多少秒？
- 答案依据来源：docs/quickstart.md, docs/timeouts.md
- 背景来源（不用于答案命中）：无
- 片段 1：`docs/quickstart.md` 第 457—457 行

```text
The default timeout for network inactivity is five seconds.
```
- 片段 2：`docs/timeouts.md` 第 3—4 行

```text
The default behavior is to raise a `TimeoutException` after 5 seconds of
network inactivity.
```

### HX-Q09（holdout, cross_zh）

- 问题：HTTPX 连接池的默认最大连接数、最大 keep-alive 连接数和空闲过期时间分别是多少？
- 答案依据来源：docs/resource-limits.md
- 背景来源（不用于答案命中）：docs/timeouts.md, docs/clients.md
- 片段 1：`docs/resource-limits.md` 第 4—5 行

```text
- `max_keepalive_connections`, number of allowable keep-alive connections, or `None` to always
allow. (Defaults 20)
```
- 片段 2：`docs/resource-limits.md` 第 6—7 行

```text
- `max_connections`, maximum number of allowable connections, or `None` for no limits.
(Default 100)
```
- 片段 3：`docs/resource-limits.md` 第 8—8 行

```text
- `keepalive_expiry`, time limit on idle keep-alive connections in seconds, or `None` for no limits. (Default 5)
```

### HX-Q10（holdout, cross_zh）

- 问题：使用 HTTPX 的流式响应时，直接访问 response.text 会发生什么？
- 答案依据来源：docs/quickstart.md
- 背景来源（不用于答案命中）：docs/async.md
- 片段 1：`docs/quickstart.md` 第 378—378 行

```text
If you're using streaming responses in any of these ways then the `response.content` and `response.text` attributes will not be available, and will raise errors if accessed. However you can also use the response streaming functionality to conditionally load the response body:
```

### HX-Q11（dev, cross_zh）

- 问题：HTTPX 默认用什么证书包验证 HTTPS 连接？
- 答案依据来源：docs/ssl.md
- 背景来源（不用于答案命中）：docs/environment_variables.md
- 片段 1：`docs/ssl.md` 第 23—23 行

```text
By default the [certifi CA bundle](https://certifiio.readthedocs.io/en/latest/) is used for SSL verification.
```

### HX-Q12（holdout, mixed_id）

- 问题：NO_PROXY 环境变量在 HTTPX 中有什么作用？
- 答案依据来源：docs/environment_variables.md
- 背景来源（不用于答案命中）：docs/proxies.md, docs/transports.md
- 片段 1：`docs/environment_variables.md` 第 41—41 行

```text
`NO_PROXY` disables the proxy for specific urls
```

### HX-Q13（dev, mixed_id）

- 问题：httpx.HTTPTransport(retries=1) 会在哪些异常时重试？
- 答案依据来源：docs/transports.md
- 背景来源（不用于答案命中）：docs/exceptions.md
- 片段 1：`docs/transports.md` 第 17—17 行

```text
Connection retries are also available via this interface. Requests will be retried the given number of times in case an `httpx.ConnectError` or an `httpx.ConnectTimeout` occurs, allowing smoother operation under flaky networks. If you need other forms of retry behaviors, such as handling read/write errors or reacting to `503 Service Unavailable`, consider general-purpose tools such as [tenacity](https://github.com/jd/tenacity).
```

### HX-Q14（dev, symptom_zh）

- 问题：请求偶尔报 PoolTimeout，可能和哪个配置有关？
- 答案依据来源：docs/timeouts.md
- 背景来源（不用于答案命中）：docs/resource-limits.md
- 片段 1：`docs/timeouts.md` 第 57—61 行

```text
* The **pool** timeout specifies the maximum duration to wait for acquiring
a connection from the connection pool. If HTTPX is unable to acquire a connection
within this time frame, a `PoolTimeout` exception is raised. A related
configuration here is the maximum number of allowable connections in the
connection pool, which is configured by the `limits` argument.
```

### HX-Q15（holdout, symptom_zh）

- 问题：通过代理访问 HTTPS 时出现 handshake operation timed out，常见原因是什么？
- 答案依据来源：docs/troubleshooting.md
- 背景来源（不用于答案命中）：docs/proxies.md
- 片段 1：`docs/troubleshooting.md` 第 30—30 行

```text
But if you get the error above, it is likely that your proxy doesn't support connecting via HTTPS. Don't worry: that's a [common gotcha](advanced/proxies.md#http-proxies).
```
- 片段 2：`docs/troubleshooting.md` 第 32—32 行

```text
Change the scheme of your HTTPS proxy to `http://...` instead of `https://...`:
```

### HX-Q16（dev, near_concept）

- 问题：connect timeout 和 read timeout 分别约束什么操作？
- 答案依据来源：docs/timeouts.md
- 背景来源（不用于答案命中）：docs/exceptions.md
- 片段 1：`docs/timeouts.md` 第 48—50 行

```text
* The **connect** timeout specifies the maximum amount of time to wait until
a socket connection to the requested host is established. If HTTPX is unable to connect
within this time frame, a `ConnectTimeout` exception is raised.
```
- 片段 2：`docs/timeouts.md` 第 51—53 行

```text
* The **read** timeout specifies the maximum duration to wait for a chunk of
data to be received (for example, a chunk of the response body). If HTTPX is
unable to receive data within this time frame, a `ReadTimeout` exception is raised.
```

### HX-Q17（holdout, near_concept）

- 问题：HTTPError、RequestError 和 HTTPStatusError 之间是什么关系？
- 答案依据来源：docs/exceptions.md, docs/quickstart.md
- 背景来源（不用于答案命中）：无
- 片段 1：`docs/exceptions.md` 第 9—29 行

```text
* HTTPError
    * RequestError
        * TransportError
            * TimeoutException
                * ConnectTimeout
                * ReadTimeout
                * WriteTimeout
                * PoolTimeout
            * NetworkError
                * ConnectError
                * ReadError
                * WriteError
                * CloseError
            * ProtocolError
                * LocalProtocolError
                * RemoteProtocolError
            * ProxyError
            * UnsupportedProtocol
        * DecodingError
        * TooManyRedirects
    * HTTPStatusError
```
- 片段 2：`docs/quickstart.md` 第 499—502 行

```text
The most important exception classes in HTTPX are `RequestError` and `HTTPStatusError`.

The `RequestError` class is a superclass that encompasses any exception that occurs
while issuing an HTTP request. These exceptions include a `.request` attribute.
```
- 片段 3：`docs/quickstart.md` 第 522—523 行

```text
There is also a base class `HTTPError` that includes both of these categories, and can be used
to catch either failed requests, or 4xx and 5xx responses.
```

### HX-Q18（dev, exact_en）

- 问题：How does the transports example enable HTTP/2 for a mounted client?
- 答案依据来源：docs/transports.md
- 背景来源（不用于答案命中）：无
- 片段 1：`docs/transports.md` 第 307—311 行

```text
mounts = {
    "all://": httpx.HTTPTransport(http2=True),
    "all://*example.org": httpx.HTTPTransport()
}
client = httpx.Client(mounts=mounts)
```

### HX-Q19（holdout, out_of_corpus）

- 问题：HTTPX 如何配置 OAuth2 客户端凭据认证？
- 答案依据来源：无
- 背景来源（不用于答案命中）：无
- 证据：资料外，冻结语料中无答案依据。

### HX-Q20（dev, exact_en）

- 问题：How many seconds of network inactivity does HTTPX allow before raising a timeout by default?
- 答案依据来源：docs/quickstart.md, docs/timeouts.md
- 背景来源（不用于答案命中）：无
- 片段 1：`docs/quickstart.md` 第 457—457 行

```text
The default timeout for network inactivity is five seconds.
```
- 片段 2：`docs/timeouts.md` 第 3—4 行

```text
The default behavior is to raise a `TimeoutException` after 5 seconds of
network inactivity.
```

