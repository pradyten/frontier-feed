package dev.frontierfeed.core.data

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

@Database(
    entities = [CardEntity::class, BundleEntity::class, SyncStateEntity::class, R2OpsEntity::class],
    version = 1,
    exportSchema = true,
)
abstract class FeedDatabase : RoomDatabase() {
    abstract fun feedDao(): FeedDao

    companion object {
        fun open(context: Context): FeedDatabase =
            Room.databaseBuilder(context.applicationContext, FeedDatabase::class.java, "feed.db").build()
    }
}
