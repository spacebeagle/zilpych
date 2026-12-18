! ZilGlulx.h -- Glulx counterpart of the zilpy runtime, included by stories generated with --glulx.
!
! The generated story provides (before the Include) these arrays and constants:
!   zr_mem (->)   the "Z-machine data memory": tables, property blocks, vocabulary, dictionary
!   zr_pt  (-->)  object -> property block address in zr_mem
!   zr_par zr_chi zr_sib (-->)  the object tree      zr_att (->) attribute bits (ZR_ATTB bytes per object)
!   zr_on  (-->)  object -> string handle (short name)   zr_an (->) object name starts with a vowel
!   zr_ss  (-->)  string handle -> string           zr_dtxt (->) dictionary words, 6 bytes each
!   ZR_NOBJ ZR_ATTB ZR_DICT ZR_DN ZR_PSIZE ZR_CENABLED, and optionally ZR_DET_RANDOM, ZR_TRACE.
! 16-bit cells hold handles (routines, strings) and zr_mem offsets (tables, dictionary words), like Z-machine values.

Array zr_bit -> 128 64 32 16 8 4 2 1;
Array zr_ev --> 4;
Array zr_lb -> 256;
Global zr_win = 0;
Global zr_empty = 0;

! ---- tree ---------------------------------------------------------------
[ zr_Loc o; if (o == 0) rfalse; return zr_par-->o; ];
[ zr_First o; if (o == 0) rfalse; return zr_chi-->o; ];
[ zr_Next o; if (o == 0) rfalse; return zr_sib-->o; ];
[ zr_In a b; if (a == 0) rfalse; return (zr_par-->a == b); ];
[ zr_Remove a p c;
    if (a == 0) rtrue;
    p = zr_par-->a;
    if (p == 0) rtrue;
    if (zr_chi-->p == a) zr_chi-->p = zr_sib-->a;
    else {
        c = zr_chi-->p;
        while (zr_sib-->c ~= a) c = zr_sib-->c;
        zr_sib-->c = zr_sib-->a;
    }
    zr_par-->a = 0;
    zr_sib-->a = 0;
    rtrue;
];
[ zr_Move a b;
    if (a == 0) rtrue;
    zr_Remove(a);
    if (b == 0) rtrue;
    zr_par-->a = b;
    zr_sib-->a = zr_chi-->b;
    zr_chi-->b = a;
    rtrue;
];

! ---- attributes -----------------------------------------------------------
[ zr_Fset o a;
    if (o == 0) rtrue;
    zr_att->(o * ZR_ATTB + a / 8) = zr_att->(o * ZR_ATTB + a / 8) | zr_bit->(a % 8);
    rtrue;
];
[ zr_Fclear o a;
    if (o == 0) rtrue;
    zr_att->(o * ZR_ATTB + a / 8) = zr_att->(o * ZR_ATTB + a / 8) & (255 - zr_bit->(a % 8));
    rtrue;
];
[ zr_Fsetp o a;
    if (o == 0) rfalse;
    return ((zr_att->(o * ZR_ATTB + a / 8) & zr_bit->(a % 8)) ~= 0);
];
[ zr_Btst a b; return ((a & b) == b); ];
[ zr_Abs a; if (a < 0) return -a; return a; ];

! ---- 16-bit memory --------------------------------------------------------
[ zr_LoadW a i v;
    a = (a & $FFFF) + 2 * i;
    v = zr_mem->a * 256 + zr_mem->(a + 1);
    if (v & $8000) v = v - $10000;
    return v;
];
[ zr_Nth a i; i = i - 1; if (i < 0 || (i & 1)) return 0; return zr_LoadW(a, i / 2); ];
[ zr_PrintZ s; if (s == 0) print "0"; else zr_PrintS(s); rtrue; ];
[ zr_LoadB a i; return zr_mem->((a & $FFFF) + i); ];
[ zr_StoreW a i v;
    a = (a & $FFFF) + 2 * i;
    zr_mem->a = (v & $FF00) / 256;
    zr_mem->(a + 1) = v & $FF;
    rtrue;
];
[ zr_StoreB a i v; zr_mem->((a & $FFFF) + i) = v & $FF; rtrue; ];

! ---- properties: block = [number][ptsize][datalen][data...], descending numbers, ended by 0 ---------
[ zr_FindP o p a n;
    a = zr_pt-->o;
    for (::) {
        n = zr_mem->a;
        if (n == 0 || n < p) rfalse;
        if (n == p) return a;
        a = a + 3 + zr_mem->(a + 2);
    }
];
[ zr_GetP o p a;
    if (o == 0) rfalse;
    if (o == ZR_PSO && p == ZR_PACT) return zr_LoadW(ZR_PSA + 5, 0);
    a = zr_FindP(o, p);
    if (a == 0) {
        if (p == ZR_PSIZE) return 5;
        rfalse;
    }
    if (zr_mem->(a + 2) == 1) return zr_mem->(a + 3);
    return zr_LoadW(a + 3, 0);
];
[ zr_PutP o p v a;
    if (o == 0) rtrue;
    if (o == ZR_PSO && p == ZR_PACT) { zr_StoreW(ZR_PSA + 5, 0, v); rtrue; }
    a = zr_FindP(o, p);
    if (a == 0) rtrue;
    if (zr_mem->(a + 2) == 1) zr_mem->(a + 3) = v & $FF;
    else zr_StoreW(a + 3, 0, v);
    rtrue;
];
[ zr_GetPT o p a;
    if (o == 0) rfalse;
    if (o == ZR_PSO && p == ZR_PACT) return ZR_PSA + 5;
    a = zr_FindP(o, p);
    if (a == 0) rfalse;
    return a + 3;
];
[ zr_PtSize p; if (p == 0) rfalse; return zr_mem->(p - 2); ];
[ zr_NextP o p a;
    if (o == 0) rfalse;
    if (p == 0) return zr_mem->(zr_pt-->o);
    a = zr_FindP(o, p);
    if (a == 0) rfalse;
    return zr_mem->(a + 3 + zr_mem->(a + 2));
];

! ---- calling routines by handle -------------------------------------------
[ zr_Ap h a b c d e;
    if (h <= 0 || h > ZR_NRT) rfalse;
    return indirect(zr_rt-->h, a, b, c, d, e);
];

! ---- output ---------------------------------------------------------------
[ zr_PrintS h; if (h > 0 && h <= ZR_NSTR) print (string) zr_ss-->h; rtrue; ];
[ zr_PrintD o  w k c;
    if (o == 0) rtrue;
    if (o == ZR_PSO) {
        ! name area: a string handle, or the dictionary text copied from a noun ($8000 + entry number)
        w = zr_LoadW(ZR_PSA, 0);
        if (zr_mem->ZR_PSA & 128) {
            k = w & $7FFF;
            for (c = 0 : c < ZR_SIG : c++) {
                if (zr_dtxt->(k * ZR_SIG + c) == 0) break;
                print (char) zr_dtxt->(k * ZR_SIG + c);
            }
        } else zr_PrintS(w);
        rtrue;
    }
    zr_PrintS(zr_on-->o);
    rtrue;
];
[ zr_PrintA o;
    if (o == 0) rtrue;
    if (zr_an->o) print "an "; else print "a ";
    zr_PrintD(o);
    rtrue;
];
[ zr_Princ s; zr_PrintS(s); rtrue; ];
[ zr_PrintB w k c;
    k = ((w & $FFFF) - ZR_DICT) / ZR_ESZ;
    if (k < 0 || k >= ZR_DN) rtrue;
    for (c = 0 : c < ZR_SIG : c++) {
        if (zr_dtxt->(k * ZR_SIG + c) == 0) break;
        print (char) zr_dtxt->(k * ZR_SIG + c);
    }
    rtrue;
];
! DIROUT with a table captures output into that table (word 0 = length, characters from byte 2) via a Glk memory stream
Array zr_capbuf -> 260;
Global zr_capstr = 0;
Global zr_capt = 0;
Global zr_up = 0;

! ---- upper window: a character grid like the zilpy runtime's upper_screen ------------
! Output sent while SCREEN 1 is selected goes to a Glk memory stream; it is applied to the grid before every
! cursor/erase/clear/window change and before INPUT, which shows the grid (zilrt/screen.py show_upper_screen).
Constant ZR_UROWS = 40;
Constant ZR_UCOLS = 120;
Array zr_us -> 4800;            ! grid, ZR_UROWS rows of ZR_UCOLS characters (0 = blank)
Array zr_uex -> 48;             ! row has been written to (Python: row key exists)
Array zr_ubuf -> 1024;
Array zr_rb -> 130;
Array zr_pk -> 260;             ! typed keys not yet returned by INPUT
Global zr_pkn = 0;
Global zr_pki = 0;
Global zr_ustr = 0;
Global zr_ur = 1;
Global zr_uc = 1;
Global zr_udirty = 0;

[ zr_SetOut;
    if (zr_capstr ~= 0) rtrue;                      ! a DIROUT capture owns the output until it ends
    if (zr_up) {
        if (zr_ustr == 0) zr_ustr = glk($0043, zr_ubuf, 1024, 1, 0);
        glk($0047, zr_ustr);
    } else glk($002F, zr_win);
    rtrue;
];
[ zr_UPut c;
    zr_udirty = 1;
    if (c == 10) { zr_ur++; zr_uc = 1; rtrue; }
    if (zr_ur >= 1 && zr_ur <= ZR_UROWS && zr_uc >= 1 && zr_uc <= ZR_UCOLS) {
        zr_us->((zr_ur - 1) * ZR_UCOLS + zr_uc - 1) = c;
        zr_uex->zr_ur = 1;
    }
    zr_uc++;
    rtrue;
];
[ zr_UFlush  len i;
    if (zr_ustr == 0) rtrue;
    glk($0044, zr_ustr, zr_ev);                     ! close the stream: its length is in word 1
    len = zr_ev-->1;
    zr_ustr = 0;
    if (len > 1024) len = 1024;
    for (i = 0 : i < len : i++) zr_UPut(zr_ubuf->i);
    zr_SetOut();                                    ! closing the current stream leaves Glk with no current stream
    rtrue;
];
[ zr_Clear w  i;
    zr_UFlush();
    zr_pkn = 0; zr_pki = 0;
    if (w == -1 || w == -2 || w == 1) {
        for (i = 0 : i < ZR_UROWS * ZR_UCOLS : i++) zr_us->i = 0;
        for (i = 0 : i < 48 : i++) zr_uex->i = 0;
        zr_ur = 1; zr_uc = 1;
    }
    rtrue;
];
[ zr_Curset r c;
    zr_UFlush();
    if (r > 0) { zr_ur = r; zr_uc = c; if (zr_uc < 1) zr_uc = 1; }
    rtrue;
];
[ zr_Erase v  i;
    zr_UFlush();
    if (zr_up && v == 1 && zr_ur >= 1 && zr_ur <= ZR_UROWS && zr_uex->zr_ur) {
        for (i = zr_uc : i <= ZR_UCOLS : i++) if (i >= 1) zr_us->((zr_ur - 1) * ZR_UCOLS + i - 1) = 0;
        zr_udirty = 1;
    }
    rtrue;
];
! zr_rb <- row r as shown (the cursor row gets a "_" at the cursor); returns its length without trailing blanks (0: blank row)
[ zr_RowFill r  i c n last;
    n = 0;
    for (i = 0 : i < ZR_UCOLS : i++) {
        c = zr_us->((r - 1) * ZR_UCOLS + i);
        if (c == 0) c = 32;
        zr_rb->i = c;
        if (c ~= 32) n = 1;
    }
    if (n == 0) return 0;
    if (r == zr_ur && zr_uc >= 1 && zr_uc <= ZR_UCOLS) {
        if (zr_rb->(zr_uc - 1) == 32) zr_rb->(zr_uc - 1) = 95;
        else {
            for (i = ZR_UCOLS - 1 : i >= zr_uc : i--) zr_rb->i = zr_rb->(i - 1);
            zr_rb->(zr_uc - 1) = 95;
        }
    }
    last = 0;
    for (i = 0 : i < ZR_UCOLS : i++) if (zr_rb->i ~= 32) last = i + 1;
    return last;
];
[ zr_ShowUpper  r i n margin lead any;
    zr_UFlush();
    if (zr_udirty == 0) rtrue;
    zr_udirty = 0;
    margin = 1000; any = 0;
    for (r = 1 : r <= ZR_UROWS : r++) {
        n = zr_RowFill(r);
        if (n == 0) continue;
        any = 1;
        for (lead = 0 : lead < n : lead++) if (zr_rb->lead ~= 32) break;
        if (lead < margin) margin = lead;
    }
    if (any == 0) rtrue;
    if (zr_capstr == 0) glk($002F, zr_win);
    new_line;
    for (r = 1 : r <= ZR_UROWS : r++) {
        n = zr_RowFill(r);
        if (n == 0) continue;
        for (i = margin : i < n : i++) print (char) zr_rb->i;
        new_line;
    }
    zr_SetOut();
    rtrue;
];

[ zr_Dirout n t  len i;
    if (t ~= 0 && t ~= 1) {
        zr_UFlush();
        zr_capt = t & $FFFF;
        zr_capstr = glk($0043, zr_capbuf, 256, 1, 0);
        glk($0047, zr_capstr);
        rtrue;
    }
    if ((n == 0 || n == -3) && zr_capstr ~= 0) {
        glk($0044, zr_capstr, zr_ev);
        len = zr_ev-->1;
        zr_capstr = 0;
        zr_SetOut();
        zr_StoreW(zr_capt, 0, len);
        for (i = 0 : i < len : i++) zr_mem->(zr_capt + 2 + i) = zr_capbuf->i;
    }
    rtrue;
];

! ---- input: READ with a V3-style text buffer and lexical buffer ---------------
[ zr_Lookup p n  k j e;
    if (n > ZR_SIG) n = ZR_SIG;
    for (k = 0 : k < ZR_DN : k++) {
        e = k * ZR_SIG;
        for (j = 0 : j < n : j++) if (zr_dtxt->(e + j) ~= zr_mem->(p + j)) break;
        if (j == n && (n == ZR_SIG || zr_dtxt->(e + n) == 0)) return ZR_DICT + ZR_ESZ * k;
    }
    return 0;
];
[ zr_Restart; @restart; rfalse; ];
[ zr_Intbl v t n  i;
    for (i = 0 : i < n : i++) if (zr_LoadW(t, i) == v) rtrue;
    rfalse;
];
! INPUT: one key. A typed line is returned a key at a time (then 13); a one-character line is that key; an empty line is 13
[ zr_Input  len i;
    if (zr_pki < zr_pkn) { i = zr_pk->zr_pki; zr_pki++; return i; }
    zr_ShowUpper();
    glk($00D0, zr_win, zr_lb, 250, 0);
    for (::) {
        glk($00C0, zr_ev);
        if (zr_ev-->0 == 3) break;
    }
    len = zr_ev-->2;
    if (len == 0) { zr_empty++; if (zr_empty > 100) quit; return 13; }
    zr_empty = 0;
    if (len > 1) {
        if (len > 250) len = 250;
        for (i = 1 : i < len : i++) zr_pk->(i - 1) = zr_lb->i;
        zr_pk->(len - 1) = 13;
        zr_pkn = len; zr_pki = 0;
    }
    return zr_lb->0;
];
[ zr_Read buf lex  mx len i c start n wi e w m;
    buf = buf & $FFFF; lex = lex & $FFFF;
    zr_UFlush();
    zr_udirty = 0; zr_pkn = 0; zr_pki = 0;           ! READ drops an unshown upper screen and unread keys (zilrt/vocab.py)
    mx = zr_mem->buf;
    if (mx == 0 || mx > 120) mx = 120;
    ! read a whole line into a scratch buffer, then keep at most mx characters (like the Z-machine READ does):
    ! a short Glk buffer would leave the rest of the line to be read as the next input
    glk($00D0, zr_win, zr_lb, 250, 0);
    for (::) {
        glk($00C0, zr_ev);
        if (zr_ev-->0 == 3) break;
    }
    len = zr_ev-->2;
    ! end of input: CheapGlk keeps answering with empty lines; give up rather than loop forever
    if (len == 0) { zr_empty++; if (zr_empty > 100) quit; } else zr_empty = 0;
    if (len > mx) len = mx;
    for (i = 0 : i < len : i++) {
        c = zr_lb->i;
        if (c >= 65 && c <= 90) c = c + 32;
        zr_mem->(buf + 1 + i) = c;
    }
    if (len < mx) zr_mem->(buf + 1 + len) = 0;      ! the buffer holds mx bytes after the length byte
    m = zr_mem->lex;
    i = 0; wi = 0;
    while (i < len && wi < m) {
        c = zr_mem->(buf + 1 + i);
        if (c == 32) { i++; continue; }
        start = i;
        if (c == 46 || c == 44 || c == 34) i++;
        else {
            while (i < len) {
                c = zr_mem->(buf + 1 + i);
                if (c == 32 || c == 46 || c == 44 || c == 34) break;
                i++;
            }
        }
        n = i - start;
        w = zr_Lookup(buf + 1 + start, n);
        e = lex + 2 + 4 * wi;
        zr_StoreW(e, 0, w);
        zr_mem->(e + 2) = n;
        zr_mem->(e + 3) = start + 1;
        wi++;
    }
    zr_mem->(lex + 1) = wi;
    rtrue;
];

! ---- misc -------------------------------------------------------------------
[ zr_Save; rfalse; ];
[ zr_Restore; rfalse; ];
[ zr_Verify; rtrue; ];
[ zr_Enable i; zr_StoreW(i, ZR_CENABLED, 1); rtrue; ];

[ zr_Xor a b; return (a | b) - (a & b); ];

#Ifdef ZR_DET_RANDOM;
Global zr_seed = 12345;
[ zr_Random n;
#Ifdef ZR_RNDLOG;
    print "<R ", n, ">^";
#Endif;
    if (n <= 0) { zr_seed = (-n) & $7FFF; return 0; }
    zr_seed = (zr_seed * 25173 + 13849) & $7FFF;
    return ((zr_seed / 16) % n) + 1;
];
#Ifnot;
[ zr_Random n; return random(n); ];
#Endif;
#Ifdef ZR_TRACE;
[ zr_Tr n; print "<<", n, ">>^"; ];
#Ifnot;
[ zr_Tr n; ];
#Endif;

[ zr_Screen n;
    zr_UFlush();
    zr_up = (n == 1);
    if (zr_up) { zr_ur = 1; zr_uc = 1; }
    zr_SetOut();                        ! (while output is being captured, the window choice applies once it ends)
    rtrue;
];
[ zr_OpenWin;
    @setiosys 2 0;
    zr_win = glk($0022);                        ! glk_window_get_root: after a restart the window already exists
    if (zr_win == 0) zr_win = glk($0023, 0, 0, 0, 3, 1);
    glk($002F, zr_win);
];
