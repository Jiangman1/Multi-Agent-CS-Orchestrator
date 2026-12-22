"""Transport-independent business error contract."""
class DomainError(Exception):
    def __init__(self, code, message, status=409, retryable=False):
        super().__init__(message)
        self.code, self.message, self.status, self.retryable = code, message, status, retryable

    def body(self, trace_id):
        return {'code': self.code, 'message': self.message, 'retryable': self.retryable, 'trace_id': trace_id}
