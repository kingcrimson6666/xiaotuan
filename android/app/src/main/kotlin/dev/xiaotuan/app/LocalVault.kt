package dev.xiaotuan.app

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import androidx.room.*
import dev.xiaotuan.core.Vault
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal object SafeBytes {
    fun keys():KeyStore=KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    private const val NAME="xt.local.v1"
    @Synchronized private fun key():SecretKey {
        (keys().getKey(NAME,null) as? SecretKey)?.let { return it }
        val gen=KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES,"AndroidKeyStore")
        gen.init(KeyGenParameterSpec.Builder(NAME,KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setKeySize(256)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        return gen.generateKey()
    }
    fun seal(name:String,text:String):ByteArray{
        val crypto=Cipher.getInstance("AES/GCM/NoPadding")
        crypto.init(Cipher.ENCRYPT_MODE,key())
        crypto.updateAAD(name.toByteArray())
        return crypto.iv+crypto.doFinal(text.toByteArray())
    }
    fun open(name:String,data:ByteArray):String{
        require(data.size>=28)
        val crypto=Cipher.getInstance("AES/GCM/NoPadding")
        crypto.init(Cipher.DECRYPT_MODE,key(),GCMParameterSpec(128,data,0,12))
        crypto.updateAAD(name.toByteArray())
        return crypto.doFinal(data,12,data.size-12).toString(Charsets.UTF_8)
    }
    @Synchronized fun forget()=keys().deleteEntry(NAME)
}
@Entity(tableName="vault")
data class SealedRow(@PrimaryKey val id:String,val payload:ByteArray)

@Dao
interface Records {
    @Query("SELECT * FROM vault WHERE id=:key") suspend fun find(key:String):SealedRow?
    @Query("SELECT * FROM vault WHERE substr(id, 1, length(:prefix))=:prefix ORDER BY rowid")
    suspend fun list(prefix:String):List<SealedRow>
    @Insert(onConflict=OnConflictStrategy.REPLACE) suspend fun put(row:SealedRow)
    @Query("DELETE FROM vault WHERE id=:key") suspend fun remove(key:String)
    @Query("DELETE FROM vault") suspend fun clear()
}
@Database(entities=[SealedRow::class],version=1,exportSchema=true)
abstract class CacheDb:RoomDatabase(){
    abstract fun data():Records
    companion object {
        fun open(context:Context)=Room.databaseBuilder(context.applicationContext,CacheDb::class.java,"xiaotuan.db").build()
    }
}
internal class LocalVault(private val db:CacheDb,scope:String):Vault{
    private val prefix=scope+"/"
    private fun open(r:SealedRow)=SafeBytes.open(r.id,r.payload)
    override suspend fun get(key:String)=db.data().find(prefix+key)?.let(::open)
    override suspend fun list(prefix:String)=db.data().list(this.prefix+prefix).associate{it.id.removePrefix(this.prefix) to open(it)}
    override suspend fun apply(entries:Map<String,String?>) {
        if(entries.isEmpty())return
        val writes=entries.map { (k,v)-> val name=prefix+k; name to v?.let { SafeBytes.seal(name,it) } }
        db.withTransaction {
            for((k,v)in writes)if(v==null)db.data().remove(k) else db.data().put(SealedRow(k,v))
        }
    }
    override suspend fun wipe(){db.data().clear()}
}
