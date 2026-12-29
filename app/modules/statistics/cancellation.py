"""长任务的取消信号。

统计执行与混合方法整合都可能跑几十秒（子进程 + 模型调用）。取消语义必须能被
**执行路径中途感知**，否则「取消」只是把任务标记成 CANCELLED，后台还在烧 CPU
和模型额度。这个异常由服务层在阶段边界抛出，任务层负责回滚未提交的结果。

放在独立模块是为了避免 ``service`` 与 ``tasks.heavy`` 互相导入成环。
"""

from __future__ import annotations


class JobCancelled(RuntimeError):
    """调用方已取消，当前这次执行应当回滚并放弃结果。"""

    code = "JOB_CANCELLED"
