//! SQLite transactions serialize catalog updates, while an OS file lock
//! keeps a bot exclusively leased across process and thread boundaries.
use super::windows_acl::secure_private_path;
use crate::core::{
    models::telegram::{TelegramBot, TelegramOwner, TelegramPoolEntry},
    ports::telegram_pool::{TelegramLease, TelegramPoolRepository},
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use rusqlite::{params, Connection, OptionalExtension, Row, TransactionBehavior};
use std::{
    fs::{self, File, OpenOptions},
    io,
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};

type SecurePath<'a> = dyn Fn(&Path, bool) -> io::Result<()> + 'a;

fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}
fn bot_from_row(row: &Row<'_>) -> rusqlite::Result<TelegramBot> {
    Ok(TelegramBot {
        bot_id: row.get("bot_id")?,
        name: row.get("name")?,
        token: row.get("token")?,
        chat_id: row.get("chat_id")?,
    })
}
pub struct FileTelegramLease {
    pub bot: TelegramBot,
    handle: Mutex<Option<File>>,
    repository: SqliteTelegramPool,
}
impl FileTelegramLease {
    pub fn new(bot: TelegramBot, handle: File, repository: SqliteTelegramPool) -> Self {
        Self {
            bot,
            handle: Mutex::new(Some(handle)),
            repository,
        }
    }
}
impl TelegramLease for FileTelegramLease {
    fn bot(&self) -> TelegramBot {
        self.bot.clone()
    }
    fn set_state(&self, state: &str) -> Result<(), String> {
        self.repository.transaction(|conn| {
            conn.execute(
                "UPDATE owners SET state = ? WHERE bot_id = ?",
                params![state, self.bot.bot_id],
            )
            .map_err(err)?;
            Ok(())
        })
    }
    fn set_chat_id(&self, chat_id: i64) -> Result<(), String> {
        self.repository.transaction(|conn| {
            conn.execute(
                "UPDATE bots SET chat_id = ? WHERE bot_id = ?",
                params![chat_id, self.bot.bot_id],
            )
            .map_err(err)?;
            Ok(())
        })
    }
    fn release(&self) -> Result<(), String> {
        self.handle.lock().take();
        Ok(())
    }
}

#[derive(Clone)]
pub struct SqliteTelegramPool {
    directory: PathBuf,
    database: PathBuf,
}
impl SqliteTelegramPool {
    pub fn new(directory: impl Into<PathBuf>) -> Result<Self, String> {
        Self::new_with(
            directory,
            cfg!(windows).then_some(&secure_private_path as &SecurePath<'_>),
            |path| Connection::open(path).map_err(err),
        )
    }
    pub fn new_with(
        directory: impl Into<PathBuf>,
        secure: Option<&SecurePath<'_>>,
        connect: impl FnOnce(&Path) -> Result<Connection, String>,
    ) -> Result<Self, String> {
        let directory = directory.into();
        let mut builder = fs::DirBuilder::new();
        builder.recursive(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&directory).map_err(err)?;
        let database = directory.join("pool.sqlite3");
        let pool = Self {
            directory,
            database,
        };
        if let Some(secure) = secure {
            secure(&pool.directory, true).map_err(err)?;
            pool.secure_database_with(secure)?;
        }
        let conn = connect(&pool.database)?;
        conn.busy_timeout(Duration::from_secs(10)).map_err(err)?;
        conn.execute_batch(concat!(
            "CREATE TABLE IF NOT EXISTS bots (",
            "bot_id INTEGER PRIMARY KEY, name TEXT NOT NULL, token TEXT NOT NULL, chat_id INTEGER);",
            "CREATE TABLE IF NOT EXISTS owners (",
            "bot_id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL, pid INTEGER NOT NULL, ",
            "workdir TEXT NOT NULL, state TEXT NOT NULL);",
            "CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY);",
            "CREATE TABLE IF NOT EXISTS topics (bot_id INTEGER, chat_id INTEGER, workdir TEXT, ",
            "thread INTEGER, session_id TEXT NOT NULL, automatic INTEGER NOT NULL, ",
            "PRIMARY KEY (bot_id, chat_id, workdir, thread), UNIQUE (bot_id, chat_id, workdir, session_id));"
        )).map_err(err)?;
        drop(conn);
        if let Some(secure) = secure {
            pool.secure_database_with(secure)?;
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&pool.database, fs::Permissions::from_mode(0o600)).map_err(err)?;
        }
        Ok(pool)
    }
    fn secure_database_with(&self, secure: &SecurePath<'_>) -> Result<(), String> {
        if self.database.exists() {
            secure(&self.database, false).map_err(err)?;
        }
        for entry in fs::read_dir(&self.directory).map_err(err)? {
            let item = entry.map_err(err)?;
            if item
                .file_name()
                .to_string_lossy()
                .starts_with("pool.sqlite3-")
                && item.path().exists()
            {
                secure(&item.path(), false).map_err(err)?;
            }
        }
        Ok(())
    }
    fn open(&self) -> Result<Connection, String> {
        let conn = Connection::open(&self.database).map_err(err)?;
        conn.busy_timeout(Duration::from_secs(10)).map_err(err)?;
        Ok(conn)
    }
    pub fn transaction<T>(
        &self,
        edit: impl FnOnce(&Connection) -> Result<T, String>,
    ) -> Result<T, String> {
        let mut conn = self.open()?;
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(err)?;
        let result = edit(&tx)?;
        tx.commit().map_err(err)?;
        Ok(result)
    }
    fn _lock(&self, bot_id: i64) -> Result<Option<File>, String> {
        let handle = OpenOptions::new()
            .append(true)
            .create(true)
            .read(true)
            .open(self.directory.join(format!("{bot_id}.lock")))
            .map_err(err)?;
        match fs2::FileExt::try_lock_exclusive(&handle) {
            Ok(()) => Ok(Some(handle)),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::PermissionDenied
                ) || cfg!(windows) && e.raw_os_error() == Some(33) =>
            {
                Ok(None)
            }
            Err(e) => Err(err(e)),
        }
    }
}
impl TelegramPoolRepository for SqliteTelegramPool {
    fn topics(
        &self,
        bot_id: i64,
        chat_id: i64,
        workdir: &str,
    ) -> Result<IndexMap<i64, (String, bool)>, String> {
        let conn = self.open()?;
        let mut query=conn.prepare("SELECT thread, session_id, automatic FROM topics WHERE bot_id=? AND chat_id=? AND workdir=?").map_err(err)?;
        let rows = query
            .query_map(params![bot_id, chat_id, workdir], |r| {
                Ok((r.get(0)?, (r.get(1)?, r.get(2)?)))
            })
            .map_err(err)?;
        rows.collect::<Result<_, _>>().map_err(err)
    }
    fn bind_topic(
        &self,
        bot_id: i64,
        chat_id: i64,
        workdir: &str,
        thread: i64,
        session_id: Option<&str>,
        automatic: bool,
    ) -> Result<(), String> {
        self.transaction(|conn| {
            if let Some(session_id)=session_id {
                conn.execute("INSERT OR REPLACE INTO topics (bot_id,chat_id,workdir,thread,session_id,automatic) VALUES (?,?,?,?,?,?)",
                    params![bot_id,chat_id,workdir,thread,session_id,automatic]).map_err(err)?;
            } else {
                conn.execute("DELETE FROM topics WHERE bot_id=? AND chat_id=? AND workdir=? AND thread=?",
                    params![bot_id,chat_id,workdir,thread]).map_err(err)?;
            }
            Ok(())
        })
    }
    fn list_bots(&self) -> Result<Vec<TelegramPoolEntry>, String> {
        self.transaction(|conn| {
            let mut query = conn
                .prepare("SELECT * FROM bots ORDER BY bot_id")
                .map_err(err)?;
            let bots = query
                .query_map([], bot_from_row)
                .map_err(err)?
                .collect::<Result<Vec<_>, _>>()
                .map_err(err)?;
            let mut entries = Vec::new();
            for bot in bots {
                let occupied = self._lock(bot.bot_id)?.is_none();
                let owner = if occupied {
                    conn.query_row(
                        "SELECT instance_id, pid, workdir, state FROM owners WHERE bot_id = ?",
                        [bot.bot_id],
                        |r| {
                            Ok(TelegramOwner {
                                instance_id: r.get(0)?,
                                pid: r.get(1)?,
                                workdir: r.get(2)?,
                                state: r.get(3)?,
                            })
                        },
                    )
                    .optional()
                    .map_err(err)?
                } else {
                    None
                };
                entries.push(TelegramPoolEntry {
                    bot,
                    occupied,
                    owner,
                });
            }
            Ok(entries)
        })
    }
    fn save(&self, bot: TelegramBot) -> Result<(), String> {
        self.transaction(|conn|{
            let _handle=self._lock(bot.bot_id)?.ok_or("Bot is owned by another instance")?;
            conn.execute("INSERT INTO bots VALUES (?, ?, ?, ?) ON CONFLICT(bot_id) DO UPDATE SET name = excluded.name, token = excluded.token, chat_id = excluded.chat_id",
                params![bot.bot_id,bot.name,bot.token,bot.chat_id]).map_err(err)?;
            Ok(())
        })
    }
    fn delete(&self, bot_id: i64) -> Result<(), String> {
        self.transaction(|conn| {
            let _handle = self
                ._lock(bot_id)?
                .ok_or("Bot is owned by another instance")?;
            conn.execute("DELETE FROM bots WHERE bot_id = ?", [bot_id])
                .map_err(err)?;
            conn.execute("DELETE FROM owners WHERE bot_id = ?", [bot_id])
                .map_err(err)?;
            Ok(())
        })
    }
    fn acquire(
        &self,
        bot_id: i64,
        owner: TelegramOwner,
    ) -> Result<Option<Arc<dyn TelegramLease>>, String> {
        self.transaction(|conn| {
            let Some(bot)=conn.query_row("SELECT * FROM bots WHERE bot_id = ?",[bot_id],bot_from_row).optional().map_err(err)? else {return Ok(None)};
            let Some(handle)=self._lock(bot_id)? else {return Ok(None)};
            conn.execute("INSERT INTO owners VALUES (?, ?, ?, ?, ?) ON CONFLICT(bot_id) DO UPDATE SET instance_id = excluded.instance_id, pid = excluded.pid, workdir = excluded.workdir, state = excluded.state",
                params![bot_id,owner.instance_id,owner.pid,owner.workdir,owner.state]).map_err(err)?;
            Ok(Some(Arc::new(FileTelegramLease::new(bot,handle,self.clone())) as Arc<dyn TelegramLease>))
        })
    }
    fn migrate(&self, bot: Option<TelegramBot>) -> Result<(), String> {
        self.transaction(|conn| {
            let migrated = conn
                .query_row(
                    "SELECT 1 FROM migrations WHERE name = 'single_bot'",
                    [],
                    |_| Ok(()),
                )
                .optional()
                .map_err(err)?;
            if migrated.is_some() {
                return Ok(());
            }
            if let Some(bot) = bot {
                conn.execute(
                    "INSERT OR IGNORE INTO bots VALUES (?, ?, ?, ?)",
                    params![bot.bot_id, bot.name, bot.token, bot.chat_id],
                )
                .map_err(err)?;
            }
            conn.execute("INSERT INTO migrations VALUES ('single_bot')", [])
                .map_err(err)?;
            Ok(())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exclusive_ownership_release_and_migration() -> Result<(), String> {
        let d = tempfile::tempdir().map_err(err)?;
        let a = SqliteTelegramPool::new(d.path())?;
        let b = SqliteTelegramPool::new(d.path())?;
        let bot = TelegramBot {
            bot_id: 7,
            name: "bot".into(),
            ..Default::default()
        };
        a.migrate(Some(bot.clone()))?;
        b.migrate(Some(TelegramBot {
            bot_id: 8,
            ..Default::default()
        }))?;
        assert_eq!(b.list_bots()?.len(), 1);
        let lease = a.acquire(7, TelegramOwner::default())?.unwrap();
        assert!(b.acquire(7, TelegramOwner::default())?.is_none());
        assert_eq!(
            b.save(bot.clone()).unwrap_err(),
            "Bot is owned by another instance"
        );
        assert!(b.delete(7).is_err());
        lease.set_chat_id(12)?;
        lease.set_state("ready")?;
        let entry = b.list_bots()?.remove(0);
        assert!(entry.occupied);
        assert_eq!(entry.owner.unwrap().state, "ready");
        assert_eq!(entry.bot.chat_id, Some(12));
        lease.release()?;
        assert!(b.list_bots()?[0].owner.is_none());
        b.delete(7)?;
        assert!(a.list_bots()?.is_empty());
        Ok(())
    }
    #[test]
    fn topics_are_unique_per_workspace() -> Result<(), String> {
        let d = tempfile::tempdir().map_err(err)?;
        let db = SqliteTelegramPool::new(d.path())?;
        db.bind_topic(1, 2, "here", 10, Some("s"), true)?;
        db.bind_topic(1, 2, "other", 10, Some("s"), false)?;
        db.bind_topic(1, 2, "here", 11, Some("s"), false)?;
        assert_eq!(
            db.topics(1, 2, "here")?,
            IndexMap::from([(11, ("s".into(), false))])
        );
        db.bind_topic(1, 2, "here", 11, None, true)?;
        assert!(db.topics(1, 2, "here")?.is_empty());
        assert_eq!(db.topics(1, 2, "other")?.len(), 1);
        Ok(())
    }
}
