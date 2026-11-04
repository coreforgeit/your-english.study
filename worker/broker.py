from taskiq import SimpleRetryMiddleware

from task_queue.broker import broker


broker.with_middlewares(SimpleRetryMiddleware())


__all__ = ('broker',)
