// Production author-envelope implementation. The compatibility decryption key
// is supplied as an authorized local build input, never committed to Git.
using System;
using System.IO;
using System.Linq;
using System.Reflection;

using System.Security.Cryptography;
using System.Runtime.InteropServices;
using System.Text;
namespace HD2AuthorPrivate {
public static class Seal {
    static readonly byte[] Magic=Encoding.ASCII.GetBytes("HD2AUTH1");
    const int Wrapped=384, Header=408, Limit=32768;
    [StructLayout(LayoutKind.Sequential)] struct Auth {
        public int size,version; public IntPtr nonce; public int nonceLen;
        public IntPtr aad; public int aadLen; public IntPtr tag; public int tagLen;
        public IntPtr mac; public int macLen,aadDone; public long dataDone; public int flags;
    }
    [DllImport("bcrypt.dll",CharSet=CharSet.Unicode)] static extern int BCryptOpenAlgorithmProvider(out IntPtr alg,string name,string provider,int flags);
    [DllImport("bcrypt.dll",CharSet=CharSet.Unicode)] static extern int BCryptSetProperty(IntPtr obj,string name,byte[] value,int length,int flags);
    [DllImport("bcrypt.dll")] static extern int BCryptGenerateSymmetricKey(IntPtr alg,out IntPtr key,IntPtr obj,int objLen,byte[] secret,int length,int flags);
    [DllImport("bcrypt.dll")] static extern int BCryptDecrypt(IntPtr key,byte[] input,int length,ref Auth info,IntPtr iv,int ivLen,byte[] output,int capacity,out int written,int flags);
    [DllImport("bcrypt.dll")] static extern int BCryptDestroyKey(IntPtr key);
    [DllImport("bcrypt.dll")] static extern int BCryptCloseAlgorithmProvider(IntPtr alg,int flags);
    static void Check(int result){if(result!=0)throw new CryptographicException("Author envelope authentication failed");}
    static byte[] Gcm(byte[] key,byte[] nonce,byte[] aad,byte[] tag,byte[] input){
        IntPtr alg=IntPtr.Zero,k=IntPtr.Zero;
        var n=GCHandle.Alloc(nonce,GCHandleType.Pinned);var a=GCHandle.Alloc(aad,GCHandleType.Pinned);var t=GCHandle.Alloc(tag,GCHandleType.Pinned);
        try {
            Check(BCryptOpenAlgorithmProvider(out alg,"AES",null,0));var mode=Encoding.Unicode.GetBytes("ChainingModeGCM\0");Check(BCryptSetProperty(alg,"ChainingMode",mode,mode.Length,0));
            Check(BCryptGenerateSymmetricKey(alg,out k,IntPtr.Zero,0,key,key.Length,0));
            var info=new Auth{size=Marshal.SizeOf(typeof(Auth)),version=1,nonce=n.AddrOfPinnedObject(),nonceLen=nonce.Length,aad=a.AddrOfPinnedObject(),aadLen=aad.Length,tag=t.AddrOfPinnedObject(),tagLen=tag.Length};
            var output=new byte[input.Length];int written;
            Check(BCryptDecrypt(k,input,input.Length,ref info,IntPtr.Zero,0,output,output.Length,out written,0));
            if(written!=output.Length)throw new CryptographicException("Invalid author envelope size");return output;
        } finally {if(k!=IntPtr.Zero)BCryptDestroyKey(k);if(alg!=IntPtr.Zero)BCryptCloseAlgorithmProvider(alg,0);n.Free();a.Free();t.Free();}
    }
    public static byte[] Decrypt(byte[] envelope, string keyFile){
        if(envelope==null||envelope.Length<Header+17||envelope.Length>Header+16+Limit||!envelope.Take(8).SequenceEqual(Magic)||BitConverter.ToInt32(envelope,8)!=envelope.Length-Header-16)throw new CryptographicException("Invalid author envelope");
        byte[] key;using(var rsa=new RSACng()){rsa.ImportParameters(ReadKey(keyFile));key=rsa.Decrypt(envelope.Skip(12).Take(Wrapped).ToArray(),RSAEncryptionPadding.OaepSHA256);}
        try {if(key.Length!=32)throw new CryptographicException("Invalid author key");return Gcm(key,envelope.Skip(Header-12).Take(12).ToArray(),envelope.Take(Header).ToArray(),envelope.Skip(Header).Take(16).ToArray(),envelope.Skip(Header+16).ToArray());}
        finally{Array.Clear(key,0,key.Length);}
    }

    // Read resources as metadata. No code from a local IAS installation is executed.
    static byte[] Resource(Assembly assembly, string name, int limit) {
        using (var stream = assembly.GetManifestResourceStream(name)) {
            if (stream == null) return null;
            if (stream.Length < 1 || stream.Length > limit) throw new InvalidDataException(name);
            using (var reader = new BinaryReader(stream)) return reader.ReadBytes((int)stream.Length);
        }
    }
    static byte[] Credential(string path) {
        if (Path.GetExtension(path).Equals(".key", StringComparison.OrdinalIgnoreCase)) {
            if (new FileInfo(path).Length > 8192) throw new InvalidDataException("Invalid author input");
            return File.ReadAllBytes(path);
        }
        var assembly = Assembly.ReflectionOnlyLoadFrom(path);
        byte[] key = Resource(assembly, "author.key", 8192);
        if (key != null) return key;
        byte[] embedded = Resource(assembly, "HD2AuthorReader.dll", 1024 * 1024);
        if (embedded == null) throw new InvalidDataException("IAS author reader missing");
        try {
            var reader = Assembly.ReflectionOnlyLoad(embedded);
            var result = Resource(reader, "author.key", 8192);
            if (result == null) throw new InvalidDataException("IAS author credential missing");
            return result;
        } finally { Array.Clear(embedded, 0, embedded.Length); }
    }
    static RSAParameters ReadKey(string keyFile) {
        var bytes = Credential(keyFile);
        try {
            using (var r = new BinaryReader(new MemoryStream(bytes))) {
                return new RSAParameters {
                    Modulus = ReadPart(r), Exponent = ReadPart(r), D = ReadPart(r),
                    P = ReadPart(r), Q = ReadPart(r), DP = ReadPart(r), DQ = ReadPart(r),
                    InverseQ = ReadPart(r)
                };
            }
        } finally { Array.Clear(bytes, 0, bytes.Length); }
    }
    static byte[] ReadPart(BinaryReader r){int n=r.ReadInt32();if(n<1||n>1024)throw new CryptographicException("Key framing invalid");var b=r.ReadBytes(n);if(b.Length!=n)throw new CryptographicException("Key truncated");return b;}
}
}
