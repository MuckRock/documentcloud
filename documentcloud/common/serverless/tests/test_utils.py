# Standard Library
import warnings

# Third Party
from redis.exceptions import TimeoutError as RedisTimeoutError

# DocumentCloud
from documentcloud.common.serverless.utils import get_redis


def test_get_redis_retries_timeouts_without_deprecation_warning():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        client = get_redis()

    deprecations = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert deprecations == []

    attempts = 0

    def fail_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RedisTimeoutError("timed out")
        return "ok"

    connection = client.connection_pool.make_connection()
    assert connection.retry.call_with_retry(fail_once, lambda _err: None) == "ok"
    assert attempts == 2
