import datetime

from telegram import Update
from telegram.constants import ChatType
from telegram.ext import ContextTypes

from settings import BotConfiguration
from utils import logger


def remove_job_if_exists(name: str, context: ContextTypes.DEFAULT_TYPE) -> bool:
    current_jobs = context.job_queue.get_jobs_by_name(name)
    if not current_jobs:
        return False
    for job in current_jobs:
        job.schedule_removal()
    return True


def should_ignore_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if update.message is None:
        user = update.effective_user
        user_id = "unknown" if user is None else user.id
        logger.info(f"Ignoring command: non-message update from user {user_id}")
        return True
    user = update.effective_user
    if update.effective_chat.type == ChatType.PRIVATE and (
        user is None or user.id != BotConfiguration.admin_id
    ):
        user_id = "unknown" if user is None else user.id
        logger.info(f"Ignoring command: private chat from user {user_id}")
        return True
    if is_old_command(update, context):
        user_id = "unknown" if user is None else user.id
        logger.info(f"Ignoring command: stale message from user {user_id}")
        return True
    return False


def is_old_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return True
    difference = abs(
        update.message.date - datetime.datetime.now(update.message.date.tzinfo)
    )
    return difference.total_seconds() > 60
