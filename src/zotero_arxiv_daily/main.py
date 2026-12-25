import os
import sys
import logging
from omegaconf import DictConfig
import hydra
from loguru import logger
import dotenv
from zotero_arxiv_daily.executor import Executor
os.environ["TOKENIZERS_PARALLELISM"] = "false"
dotenv.load_dotenv()

def _send_failure_alert(config, exc: Exception) -> None:
    """运行失败时发一封告警邮件：静默失败比多收一封邮件更糟。"""
    from datetime import datetime, timezone
    from zotero_arxiv_daily.utils import send_email

    html = (
        '<div style="font-family:Arial,sans-serif;font-size:14px;color:#333">'
        "<h3 style='color:#b91c1c'>Zotero arXiv Daily 运行失败</h3>"
        f"<p>时间（UTC）：{datetime.now(timezone.utc).isoformat()}</p>"
        f"<pre style='white-space:pre-wrap;background:#f4f6fa;padding:10px;border-radius:6px'>{exc!r}</pre>"
        "<p>请到仓库的 Actions 页面查看运行日志。</p></div>"
    )
    try:
        send_email(config, html)
        logger.warning("Failure alert email sent")
    except Exception as send_exc:
        logger.error(f"Failed to send failure alert email: {send_exc}")


@hydra.main(version_base=None, config_path="../../config", config_name="default")
def main(config:DictConfig):
    # Configure loguru log level based on config
    log_level = "DEBUG" if config.executor.debug else "INFO"
    logger.remove()  # Remove default handler
    logger.add(
        sys.stdout,
        level=log_level,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
    )
    
    for logger_name in logging.root.manager.loggerDict:
        if "zotero_arxiv_daily" in logger_name:
            continue
        logging.getLogger(logger_name).setLevel(logging.WARNING)

    if config.executor.debug:
        logger.info("Debug mode is enabled")
    
    executor = Executor(config)
    try:
        executor.run()
    except Exception as exc:
        logger.exception(f"Run failed: {exc}")
        _send_failure_alert(config, exc)
        raise

if __name__ == '__main__':
    main()