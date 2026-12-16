"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: SFCInitStepNotFirst"
(* RETIRED: A SEQINITSTEP is not the first element of the sequence.
   The former SL-V022 placement check is retired.
   Expected: parses and validates with no diagnostics. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Output: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE NotFirst COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQSTEP StepA
         ACTIVECODE
            Output = 0;
      SEQTRANSITION TrA WAIT_FOR True
      SEQINITSTEP WrongOrder
         ACTIVECODE
            Output = 1;
      SEQTRANSITION TrDone WAIT_FOR True
   ENDSEQUENCE

ENDDEF (*BasePicture*);
