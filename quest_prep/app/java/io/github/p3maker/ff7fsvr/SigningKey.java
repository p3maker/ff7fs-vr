package io.github.p3maker.ff7fsvr;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigInteger;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.util.Enumeration;

/**
 * The key that signs the game this app builds. Android only updates an installed app signed with
 * the same key, so the key is kept as a PKCS#12 file the user can back up (and can bring from a
 * PC build: keytool -importkeystore -deststoretype PKCS12).
 */
public final class SigningKey {
    public final PrivateKey privateKey;
    public final X509Certificate certificate;

    private SigningKey(PrivateKey privateKey, X509Certificate certificate) {
        this.privateKey = privateKey;
        this.certificate = certificate;
    }

    /** Loads the first private key entry of a PKCS#12 file. */
    public static SigningKey load(File p12, char[] password) throws IOException, GeneralSecurityException {
        KeyStore ks = KeyStore.getInstance("PKCS12");
        try (InputStream in = new FileInputStream(p12)) {
            ks.load(in, password);
        }
        for (Enumeration<String> e = ks.aliases(); e.hasMoreElements(); ) {
            String alias = e.nextElement();
            if (ks.isKeyEntry(alias)) {
                return new SigningKey((PrivateKey) ks.getKey(alias, password),
                        (X509Certificate) ks.getCertificate(alias));
            }
        }
        throw new GeneralSecurityException("No private key in " + p12.getName());
    }

    /** A new RSA-2048 key with a self-signed certificate valid for 30 years, saved to p12. */
    public static SigningKey generate(File p12, char[] password) throws IOException, GeneralSecurityException {
        KeyPairGenerator gen = KeyPairGenerator.getInstance("RSA");
        gen.initialize(2048, new SecureRandom());
        KeyPair pair = gen.generateKeyPair();
        X509Certificate cert = selfSigned(pair, "CN=FF7FS Quest Local Preservation, O=Community, C=US");
        SigningKey key = new SigningKey(pair.getPrivate(), cert);
        key.save(p12, password);
        return key;
    }

    /** Writes this key as a PKCS#12 file (alias ff7fs-quest, as the PC build's keystore). */
    public void save(File p12, char[] password) throws IOException, GeneralSecurityException {
        KeyStore ks = KeyStore.getInstance("PKCS12");
        ks.load(null, null);
        ks.setKeyEntry("ff7fs-quest", privateKey, password, new java.security.cert.Certificate[] {certificate});
        File parent = p12.getParentFile();
        if (parent != null && !parent.isDirectory() && !parent.mkdirs()) throw new IOException("mkdir " + parent);
        File tmp = new File(p12.getPath() + ".tmp");
        try (OutputStream out = new FileOutputStream(tmp)) {
            ks.store(out, password);
        }
        if (!tmp.renameTo(p12)) throw new IOException("rename " + tmp + " -> " + p12);
    }

    // ---------------------------------------------------------------- minimal X.509 v3 (DER)

    private static final byte[] OID_SHA256_RSA = {0x2a, (byte) 0x86, 0x48, (byte) 0x86, (byte) 0xf7, 0x0d, 0x01, 0x01, 0x0b};
    private static final byte[] OID_CN = {0x55, 0x04, 0x03};
    private static final byte[] OID_O = {0x55, 0x04, 0x0a};
    private static final byte[] OID_C = {0x55, 0x04, 0x06};

    private static X509Certificate selfSigned(KeyPair pair, String dnText) throws GeneralSecurityException {
        byte[] algorithm = seq(tlv(0x06, OID_SHA256_RSA), tlv(0x05, new byte[0]));
        byte[] name = distinguishedName(dnText);
        long now = System.currentTimeMillis();
        byte[] validity = seq(time(now - 86_400_000L), time(now + 30L * 365 * 86_400_000L));
        byte[] serial = new BigInteger(63, new SecureRandom()).add(BigInteger.ONE).toByteArray();
        byte[] tbs = seq(
                tlv(0xa0, tlv(0x02, new byte[] {2})),           // version v3
                tlv(0x02, serial),
                algorithm, name, validity, name,
                pair.getPublic().getEncoded());                  // SubjectPublicKeyInfo
        Signature s = Signature.getInstance("SHA256withRSA");
        s.initSign(pair.getPrivate());
        s.update(tbs);
        byte[] sigBits = s.sign();
        byte[] bitString = new byte[sigBits.length + 1];
        System.arraycopy(sigBits, 0, bitString, 1, sigBits.length);
        byte[] der = seq(tbs, algorithm, tlv(0x03, bitString));
        return (X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(new ByteArrayInputStream(der));
    }

    private static byte[] distinguishedName(String dn) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (String part : dn.split(",\\s*")) {
            String[] kv = part.split("=", 2);
            byte[] oid = kv[0].equals("CN") ? OID_CN : kv[0].equals("O") ? OID_O : OID_C;
            int type = kv[0].equals("C") ? 0x13 : 0x0c;     // PrintableString for C, UTF8String else
            byte[] rdn = tlv(0x31, seq(tlv(0x06, oid), tlv(type, kv[1].getBytes(java.nio.charset.StandardCharsets.UTF_8))));
            out.write(rdn, 0, rdn.length);
        }
        return tlv(0x30, out.toByteArray());
    }

    private static byte[] time(long millis) {
        java.text.SimpleDateFormat f = new java.text.SimpleDateFormat("yyyyMMddHHmmss'Z'", java.util.Locale.US);
        f.setTimeZone(java.util.TimeZone.getTimeZone("UTC"));
        String t = f.format(new java.util.Date(millis));
        if (t.compareTo("20500101000000Z") < 0) return tlv(0x17, t.substring(2).getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        return tlv(0x18, t.getBytes(java.nio.charset.StandardCharsets.US_ASCII));
    }

    private static byte[] seq(byte[]... parts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] p : parts) out.write(p, 0, p.length);
        return tlv(0x30, out.toByteArray());
    }

    private static byte[] tlv(int tag, byte[] value) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(tag);
        int n = value.length;
        if (n < 0x80) {
            out.write(n);
        } else if (n < 0x100) {
            out.write(0x81);
            out.write(n);
        } else if (n < 0x10000) {
            out.write(0x82);
            out.write(n >> 8);
            out.write(n);
        } else {
            out.write(0x83);
            out.write(n >> 16);
            out.write(n >> 8);
            out.write(n);
        }
        out.write(value, 0, value.length);
        return out.toByteArray();
    }
}
