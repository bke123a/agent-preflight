from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker


def connect(url: str) -> sessionmaker[Session]:
    engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=5,
        connect_args={"connect_timeout": 5},
    )
    return sessionmaker(engine, expire_on_commit=False)
