package dev.frontierfeed.core.data

import android.content.Context
import androidx.room.AutoMigration
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

@Database(
    entities = [
        CardEntity::class, BundleEntity::class, SyncStateEntity::class, R2OpsEntity::class,
        CardStateEntity::class, GestureEntity::class,
    ],
    version = 2,
    exportSchema = true,
    // 1 -> 2 (#59) only adds tables and a column with a default, which Room migrates by itself
    // from the committed schema files. FeedDatabaseTest checks it on a real version-1 file.
    autoMigrations = [AutoMigration(from = 1, to = 2)],
)
abstract class FeedDatabase : RoomDatabase() {
    abstract fun feedDao(): FeedDao
    abstract fun readingDao(): ReadingDao

    companion object {
        fun open(context: Context): FeedDatabase =
            Room.databaseBuilder(context.applicationContext, FeedDatabase::class.java, "feed.db").build()
    }
}
