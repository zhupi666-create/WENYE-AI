"""外部服务适配层：只做签名、协议与结果规范化，不承载业务状态。

当前只有腾讯云 ASR。所有实现必须共用同一适配器接口（``submit_task`` /
``describe_task`` / ``normalize_result``），切换 SDK 或纯 HTTP 实现时上层契约不变。
"""
