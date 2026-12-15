"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-15-12:00:00.000, name: AssignmentTemporalAndRecordSameType"
(* INVALID: ordinary assignment rejects same-type record, time, and duration assignments. Expected: SL-V029 for each. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Rec = RECORD DateCode_ 1
      Value: integer := 0;
   ENDDEF (*Rec*);

LOCALVARIABLES
   FirstRec: Rec;
   SecondRec: Rec;
   FirstTime: time := Time_Value "2026-01-01-00:00:00.000";
   SecondTime: time := Time_Value "2026-01-01-00:00:00.000";
   FirstDuration: duration := Duration_Value "1s";
   SecondDuration: duration := Duration_Value "1s";

ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      FirstRec = SecondRec;
      FirstTime = SecondTime;
      FirstDuration = SecondDuration;


ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
