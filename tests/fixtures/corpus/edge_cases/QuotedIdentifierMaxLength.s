"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: QuotedIdMax20"
(* EDGE CASE: A quoted identifier with exactly 20 bytes including its two
   single-quote delimiters, so the body has 18 characters.
   20 bytes is the declared maximum; a longer spelling still parses and
   reports SL-V038 at the declaration (see invalid/IdentifierTooLong.s).
   Expected: strict syntax-check passes. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   'EighteenCharName01': integer  := 0;
   'EighteenCharName02': integer  := 1;
   Sink: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      'EighteenCharName01' = 'EighteenCharName01' + 1;
      'EighteenCharName02' = 'EighteenCharName02' + 1;
      Sink = 'EighteenCharName01' + 'EighteenCharName02';

ENDDEF (*BasePicture*);
