from core.models.user import User
from core.models.article import Article
from core.models.config_management import ConfigManagement
from core.models.feed import Feed
from core.models.message_task import MessageTask
from core.models.cascade_node import CascadeNode, CascadeSyncLog
from core.models.cascade_task_allocation import CascadeTaskAllocation
from core.models.filter_rule import FilterRule
from core.db import Db,DB
from core.config import cfg
from core.auth import pwd_context
import time
import os
from core.print import print_info, print_error
def init_user(_db: Db):
    try:
      username,password=os.getenv("USERNAME", "admin"),os.getenv("PASSWORD", "admin@123")
      session=_db.get_session()
      
      # 检查用户是否已存在
      existing_user = session.query(User).filter(User.username == username).first()
      
      if existing_user:
          # 用户已存在，更新为管理员权限
          existing_user.role = 'admin'
          existing_user.is_active = True
          session.commit()
          print_info(f"用户已存在，已更新为管理员权限：{username}")
      else:
          # 用户不存在，创建新用户
          import uuid
          session.add(User(
              id=0,
              username=username,
              password_hash=pwd_context.hash(password),
              role='admin',
              is_active=True,
          ))
          session.commit()
          print_info(f"初始化用户成功,请使用以下凭据登录：{username}")
          # 安全提示：默认弱密码风险高，公网部署极易被暴力破解
          if password == "admin@123":
              print_info("⚠️  安全警告：当前使用默认密码 admin@123 创建管理员账户！")
              print_info("   请登录系统后立即修改密码，或通过环境变量 PASSWORD 设置强密码后重新初始化。")
    except Exception as e:
        # print_error(f"Init error: {str(e)}")
        pass
def sync_models():
     # 同步模型到表结构
         from data_sync import DatabaseSynchronizer
         DB.create_tables()
         time.sleep(3)
         synchronizer = DatabaseSynchronizer(db_url=cfg.get("db",""))
         synchronizer.sync()
         print_info("模型同步完成")

     

 
def init():
    sync_models()
    init_user(DB)

if __name__ == '__main__':
    init()