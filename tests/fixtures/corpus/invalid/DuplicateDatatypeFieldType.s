"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: DuplicateDatatypeFieldType"
(* INVALID: one datatype name declared twice in one unit.
   Duplicate record detection is independent of datecode and reports SL-V001.
   The two shapes also leave Holder.Value unproven, so the assignment stays silent.
   Expected: SL-V001. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Rec = RECORD DateCode_ 2
      Value: integer;
   ENDDEF (*Rec*);
   Rec = RECORD DateCode_ 3
      Value: boolean;
   ENDDEF (*Rec*);

LOCALVARIABLES
   Holder: Rec;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ModuleCode
EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   Holder.Value = 5;
ENDDEF (*BasePicture*);
